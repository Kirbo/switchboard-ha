"""Services that map to Switchboard's `POST /api/command` action executor.

A generic `run_action` passthrough (forward-compatible with the additive action list in
docs/HA.md) plus typed conveniences for the actions worth a proper UI: `obs_scene_set`,
`twitch_go_live`, `overlay_alert_show`, `machine_state_set`, `ha_light_flash`, `afk_snooze`,
`input_overlay_show`/`_hide`/`_toggle`,
`afk_reset_idle`, and the alert-preset queue controls `alert_skip` / `alert_pause` /
`alert_resume` / `alert_replay` (`overlay_alert_skip` / … — app 2026-10-15), and the app
2026-10-21 machine controls: `discord_voice` (the local Discord client's mute / deafen / input
mode → `discord_voice_*`), `set_volume` (an OBS input's fader → `obs_audio_volume_*`, or the
machine's output → `machine_audio_volume_*`) and `spotify_skip` (`spotify_next` / `_previous`),
and the app 2026-11-08 `play_sound` (a built-in sound on the machine's speakers →
`machine_sound_play`; never a file path — the app refuses those from outside).
`ha_light_flash` (like `ha_service_call` and `discord_webhook_send`) requires the **global**
External API token — a scope-limited plugin token cannot call it.

`run_action` also takes the contract's optional `target_peer_id` to run the action on a paired
peer machine (its `target` is then that peer's connection id, sent verbatim), and the Auto
Twitch account / Discord routes (docs/HA.md Commands): `target: auto` is sent verbatim as the
Auto sentinel, and the optional `discord_route` / `twitch_account` / `multi_live` fields are
merged into `action_params` under the contract's own keys.

Targets accept a friendly connection label or a raw id;
anything that doesn't resolve to a known connection is passed through unchanged (so action
sentinels like `spotify`, or ids from a not-yet-refreshed list, still work — the backend
validates and 400s if truly wrong).

Every service is **admin-only** by default (SB-00231): each one runs with the Switchboard API
token the entry holds — usually the global one, which reaches every action, `ha_service_call` back
into Home Assistant included. `_authorize` mirrors Home Assistant's own admin services
(`async_register_admin_service`): a call with no user (an automation, the system) runs,
an unknown user raises `UnknownUser`, a non-admin user raises `Unauthorized` — unless the
`allow_non_admin_services` option is on for every instance the call can reach (see
`_non_admin_allowed`). It is checked per call, so toggling the option needs no reload.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv
import voluptuous as vol

from .api import SwitchboardAccessError, SwitchboardApiError, SwitchboardRateLimitError
from .const import CONF_ALLOW_NON_ADMIN_SERVICES, DOMAIN

SERVICE_RUN_ACTION = "run_action"
SERVICE_OBS_SCENE_SET = "obs_scene_set"
SERVICE_GO_LIVE = "go_live"
SERVICE_APPLY_SCENE_STREAM_INFO = "apply_scene_stream_info"
SERVICE_OVERLAY_ALERT = "overlay_alert"
SERVICE_SET_MACHINE_STATE = "set_machine_state"
SERVICE_LIGHT_FLASH = "light_flash"
SERVICE_AFK_SNOOZE = "afk_snooze"
SERVICE_AFK_RESET_IDLE = "afk_reset_idle"
SERVICE_SET_INPUT_OVERLAY_VISIBLE = "set_input_overlay_visible"
SERVICE_SET_NOW_PLAYING_OVERLAY_VISIBLE = "set_now_playing_overlay_visible"
SERVICE_SET_INPUT_OVERLAY_PLATE = "set_input_overlay_plate"
SERVICE_SET_VARIABLE = "set_variable"
SERVICE_ADD_TO_VARIABLE = "add_to_variable"
# Alert-preset queue controls → `overlay_alert_<control>` (docs/HA.md "Alert presets").
SERVICE_ALERT_SKIP = "alert_skip"
SERVICE_ALERT_PAUSE = "alert_pause"
SERVICE_ALERT_RESUME = "alert_resume"
SERVICE_ALERT_REPLAY = "alert_replay"
ALERT_CONTROLS = {
    SERVICE_ALERT_SKIP: "overlay_alert_skip",
    SERVICE_ALERT_PAUSE: "overlay_alert_pause",
    SERVICE_ALERT_RESUME: "overlay_alert_resume",
    SERVICE_ALERT_REPLAY: "overlay_alert_replay",
}
SERVICE_DISCORD_VOICE = "discord_voice"
SERVICE_SET_VOLUME = "set_volume"
SERVICE_SPOTIFY_SKIP = "spotify_skip"
SERVICE_PLAY_SOUND = "play_sound"

# `discord_voice` service action → the contract's action id (docs/HA.md Commands, app 2026-10-21).
DISCORD_VOICE_ACTIONS = {
    "mute": "discord_voice_mute",
    "unmute": "discord_voice_unmute",
    "toggle_mute": "discord_voice_mute_toggle",
    "deafen": "discord_voice_deafen",
    "undeafen": "discord_voice_undeafen",
    "toggle_deafen": "discord_voice_deafen_toggle",
    "set_mode": "discord_voice_mode_set",
    "toggle_mode": "discord_voice_mode_toggle",
}
DISCORD_VOICE_MODES = ["voice_activity", "push_to_talk"]

# `set_volume`: what it moves, how, and in which unit (docs/HA.md Commands, app 2026-10-21).
VOLUME_OBS_INPUT = "obs_input"
VOLUME_SYSTEM_OUTPUT = "system_output"
VOLUME_TARGETS = [VOLUME_OBS_INPUT, VOLUME_SYSTEM_OUTPUT]
VOLUME_MODES = ["set", "up", "down"]
UNIT_DB = "db"
UNIT_PERCENT = "percent"
VOLUME_UNITS = [UNIT_DB, UNIT_PERCENT]

SPOTIFY_SKIP = {"next": "spotify_next", "previous": "spotify_previous"}

# `play_sound`: the built-in synth presets (`shared/sound-recipes.json` in the app; docs/HA.md
# Commands, `machine_sound_play`, app 2026-11-08). A free-text `preset` is passed on as typed — the
# app answers an unknown id with a 400 — so a preset added later works without a release here;
# these are only what the service's UI offers. There is NO file option: the app refuses `sound.file`
# (and `preset: custom`) from outside, since a path would let a token holder probe the filesystem.
SOUND_PRESETS = [
    "blip",
    "pop",
    "ding",
    "chime",
    "pluck",
    "knock",
    "double",
    "drop",
    "rise",
    "click",
]
# The app refuses this one from outside (it means "play the `file`"): said here, with the reason,
# instead of as an opaque HTTP 400.
SOUND_PRESET_CUSTOM = "custom"
# The app's OBS-style volume scale (`SoundParams.volume`): 0–500, 100 = the base level.
SOUND_VOLUME_MAX = 500

ATTR_ACTION_TYPE = "action_type"
ATTR_TARGET = "target"
ATTR_TARGET_PEER_ID = "target_peer_id"
ATTR_ACCOUNT_ID = "account_id"
ATTR_OBS_ID = "obs_id"
ATTR_VALUE = "value"
ATTR_ACTION_PARAMS = "action_params"
ATTR_SCENE = "scene"
ATTR_TEXT = "text"
ATTR_STATE = "state"
ATTR_ENTRY_ID = "entry_id"
ATTR_ENTITY_ID = "entity_id"
ATTR_FLASHES = "flashes"
ATTR_COLOR = "color"
ATTR_BRIGHTNESS = "brightness"
ATTR_VARIABLE = "variable"
ATTR_AMOUNT = "amount"
ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"
ATTR_ON_MS = "on_ms"
ATTR_OFF_MS = "off_ms"
ATTR_TRANSITION_MS = "transition_ms"
ATTR_STEPS = "steps"
ATTR_BETWEEN = "between"
ATTR_SECONDS = "seconds"
ATTR_VISIBLE = "visible"
ATTR_PLATE = "plate"
ATTR_DISCORD_ROUTE = "discord_route"
ATTR_TWITCH_ACCOUNT = "twitch_account"
ATTR_MULTI_LIVE = "multi_live"
ATTR_PRESET = "preset"
ATTR_ACTION = "action"
ATTR_MODE = "mode"
ATTR_INPUT = "input"
ATTR_CONNECTION = "connection"
ATTR_DEVICE = "device"
ATTR_UNIT = "unit"
ATTR_DIRECTION = "direction"
ATTR_VOLUME = "volume"

# docs/HA.md Commands: the Auto Twitch account — the account the trigger came from, else the one
# that is live on the machine running the action (an /api command has no trigger, so: the live
# one). It never falls back to an offline default account: nothing resolved = skipped. A SENTINEL,
# sent verbatim: never resolved as a label (an account could be labelled "auto").
AUTO_ACCOUNT = "auto"
# What Auto does when several accounts are live; absent = "default" (the default account if it is
# one of the live ones, else skip).
MULTI_LIVE_CHOICES = ["default", "skip", "all"]

# Every service takes an optional entry_id so a specific Switchboard instance can be addressed
# when several machines are configured (without it, the first entry wins).
_ENTRY_FIELD = {vol.Optional(ATTR_ENTRY_ID, default=""): cv.string}

RUN_ACTION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ACTION_TYPE): cv.string,
        vol.Optional(ATTR_TARGET, default=""): cv.string,
        vol.Optional(ATTR_VALUE, default=""): cv.string,
        vol.Optional(ATTR_ACTION_PARAMS, default=dict): dict,
        # docs/HA.md Commands: routes the action to that paired peer over the encrypted mesh; the
        # target then names a connection ON THAT PEER (ids from `GET /api/peers`). Blank = local.
        vol.Optional(ATTR_TARGET_PEER_ID, default=""): cv.string,
        # docs/HA.md Commands (Discord routes): a route NAME for discord_webhook_send with a blank
        # target, the Twitch account it resolves through (label/id, or "auto" = the Auto account),
        # and what Auto does with several live accounts. Merged into action_params.
        vol.Optional(ATTR_DISCORD_ROUTE): cv.string,
        vol.Optional(ATTR_TWITCH_ACCOUNT): cv.string,
        vol.Optional(ATTR_MULTI_LIVE): vol.In(MULTI_LIVE_CHOICES),
        **_ENTRY_FIELD,
    }
)

OBS_SCENE_SET_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TARGET): cv.string,
        vol.Required(ATTR_SCENE): cv.string,
        **_ENTRY_FIELD,
    }
)

# `twitch_stream_info_apply` — re-apply the Twitch Stream Info mapped to the OBS connection's
# CURRENT scene (title, category, language, tags, labels), as a scene switch would — following the
# scene's link when it takes its Stream Info from another OBS (docs/HA.md, 2026-09-29). Target only.
APPLY_SCENE_STREAM_INFO_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TARGET): cv.string,
        **_ENTRY_FIELD,
    }
)

# `twitch_go_live` — composite (docs/HA.md Commands): fetch the account's stream key, set it on
# the target OBS AND start its stream as one operation, then make the account Switchboard's
# default. The key itself never rides any request/response/event — this payload is ids only.
GO_LIVE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ACCOUNT_ID): cv.string,
        vol.Optional(ATTR_OBS_ID, default=""): cv.string,
        **_ENTRY_FIELD,
    }
)

OVERLAY_ALERT_SCHEMA = vol.Schema({vol.Required(ATTR_TEXT): cv.string, **_ENTRY_FIELD})

SET_MACHINE_STATE_SCHEMA = vol.Schema(
    {vol.Required(ATTR_STATE): vol.In(["afk", "active"]), **_ENTRY_FIELD}
)

# Switchboard user variables (counters, mode flags). The name rides action_params.variable; the
# value/amount is the command's `value`. Switchboard lowercases the name and creates the variable
# on first write, so no setup step is needed from here.
SET_VARIABLE_SCHEMA = vol.Schema(
    {vol.Required(ATTR_VARIABLE): cv.string, vol.Required(ATTR_VALUE): cv.string, **_ENTRY_FIELD}
)

ADD_TO_VARIABLE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_VARIABLE): cv.string,
        vol.Optional(ATTR_AMOUNT, default=1): vol.Coerce(float),
        **_ENTRY_FIELD,
    }
)

# One step of a flash's colour sequence: a colour and (optionally) its own hold.
_FLASH_STEP_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_COLOR): cv.string,
        vol.Optional(ATTR_ON_MS): vol.All(vol.Coerce(int), vol.Range(min=100, max=5000)),
    }
)

# `ha_light_flash` — everything rides in action_params.ha_flash; only `entity_id` is required.
# Ranges mirror the clamps the app applies at perform time (docs/HA.md Commands).
LIGHT_FLASH_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.string,
        vol.Optional(ATTR_TARGET, default=""): cv.string,
        vol.Optional(ATTR_FLASHES): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
        vol.Optional(ATTR_COLOR): cv.string,
        vol.Optional(ATTR_BRIGHTNESS): vol.All(vol.Coerce(int), vol.Range(min=1, max=255)),
        vol.Optional(ATTR_COLOR_TEMP_KELVIN): vol.All(
            vol.Coerce(int), vol.Range(min=2000, max=6500)
        ),
        vol.Optional(ATTR_ON_MS): vol.All(vol.Coerce(int), vol.Range(min=100, max=5000)),
        vol.Optional(ATTR_OFF_MS): vol.All(vol.Coerce(int), vol.Range(min=100, max=5000)),
        vol.Optional(ATTR_TRANSITION_MS): vol.All(vol.Coerce(int), vol.Range(min=0, max=5000)),
        # The colours of one loop, in order (up to 8); absent = the single `color`.
        vol.Optional(ATTR_STEPS): vol.All(
            cv.ensure_list, [_FLASH_STEP_SCHEMA], vol.Length(min=1, max=8)
        ),
        # What the light does between two loops.
        vol.Optional(ATTR_BETWEEN): vol.In(("off", "previous", "none")),
        **_ENTRY_FIELD,
    }
)

# 0 cancels an active snooze; the app caps the accumulated window at 4 h.
AFK_SNOOZE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_SECONDS): vol.All(vol.Coerce(int), vol.Range(min=0, max=4 * 60 * 60)),
        **_ENTRY_FIELD,
    }
)

AFK_RESET_IDLE_SCHEMA = vol.Schema(dict(_ENTRY_FIELD))
# `visible` is a string on purpose: HA's boolean selector can't express the third value, and
# `toggle` is what a single automation button wants.
SET_INPUT_OVERLAY_VISIBLE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_VISIBLE, default="toggle"): vol.In(["true", "false", "toggle"]),
        **_ENTRY_FIELD,
    }
)

# The side plate the mouse on the input overlays draws (the Razer Naga V3 Pro's three).
SET_INPUT_OVERLAY_PLATE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PLATE): vol.In(["12", "6", "2"]),
        **_ENTRY_FIELD,
    }
)

# The alert preset by id or name (the app matches names case-insensitively); blank = every preset.
ALERT_CONTROL_SCHEMA = vol.Schema(
    {vol.Optional(ATTR_PRESET, default=""): cv.string, **_ENTRY_FIELD}
)


def _discord_mode_rule(data: dict[str, Any]) -> dict[str, Any]:
    """`mode` belongs to `set_mode` alone: required there, refused anywhere else (a `mode` on a
    toggle would read as if it chose the toggle's result, which it cannot)."""
    if data[ATTR_ACTION] == "set_mode" and not data.get(ATTR_MODE):
        raise vol.Invalid("`mode` is required when `action` is set_mode", path=[ATTR_MODE])
    if data[ATTR_ACTION] != "set_mode" and data.get(ATTR_MODE):
        raise vol.Invalid("`mode` only applies to `action: set_mode`", path=[ATTR_MODE])
    return data


# `discord_voice` acts on the Switchboard MACHINE's own Discord client — no connection. The
# optional `target_peer_id` runs it on a paired peer's client instead (docs/HA.md Commands:
# "Machine audio and Discord voice act on a machine, not a connection"), as `run_action` does.
DISCORD_VOICE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_ACTION): vol.In(list(DISCORD_VOICE_ACTIONS)),
            vol.Optional(ATTR_MODE): vol.In(DISCORD_VOICE_MODES),
            vol.Optional(ATTR_TARGET_PEER_ID, default=""): cv.string,
            **_ENTRY_FIELD,
        }
    ),
    _discord_mode_rule,
)


def _volume_rule(data: dict[str, Any]) -> dict[str, Any]:
    """The cross-field rules of `set_volume` — each one a call the app would refuse or quietly
    read another way, so it fails here with the reason instead of as an opaque HTTP 400."""
    target, mode = data[ATTR_TARGET], data[ATTR_MODE]
    amount, unit = data.get(ATTR_AMOUNT), data.get(ATTR_UNIT)
    if target == VOLUME_OBS_INPUT:
        if not data.get(ATTR_INPUT, "").strip():
            raise vol.Invalid(
                "`input` (the OBS mixer name) is required for obs_input", [ATTR_INPUT]
            )
        if data.get(ATTR_DEVICE):
            raise vol.Invalid("`device` only applies to system_output", [ATTR_DEVICE])
    else:
        # The OS output only speaks percent; an OBS input name or connection here is a mix-up.
        if unit == UNIT_DB:
            raise vol.Invalid("system_output is set in percent, not dB", [ATTR_UNIT])
        for key in (ATTR_INPUT, ATTR_CONNECTION):
            if data.get(key):
                raise vol.Invalid(f"`{key}` only applies to obs_input", [key])
    if mode == "set" and amount is None:
        raise vol.Invalid("`amount` is required when `mode` is set", [ATTR_AMOUNT])
    if mode != "set" and amount is not None and amount <= 0:
        # The direction is the mode's job; a negative step would make `up` go down.
        raise vol.Invalid("the step `amount` must be positive — use mode up or down", [ATTR_AMOUNT])
    if amount is not None and (unit == UNIT_PERCENT or target == VOLUME_SYSTEM_OUTPUT):
        if not 0 <= amount <= 100:
            raise vol.Invalid("a percent `amount` must be between 0 and 100", [ATTR_AMOUNT])
    return data


SET_VOLUME_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_TARGET): vol.In(VOLUME_TARGETS),
            vol.Optional(ATTR_INPUT, default=""): cv.string,
            vol.Optional(ATTR_CONNECTION, default=""): cv.string,
            vol.Optional(ATTR_DEVICE, default=""): cv.string,
            vol.Optional(ATTR_MODE, default="set"): vol.In(VOLUME_MODES),
            # dB range = OBS's own fader (-100..26); percent is checked in `_volume_rule`.
            vol.Optional(ATTR_AMOUNT): vol.All(vol.Coerce(float), vol.Range(min=-100, max=100)),
            vol.Optional(ATTR_UNIT): vol.In(VOLUME_UNITS),
            vol.Optional(ATTR_TARGET_PEER_ID, default=""): cv.string,
            **_ENTRY_FIELD,
        }
    ),
    _volume_rule,
)

SPOTIFY_SKIP_SCHEMA = vol.Schema(
    {vol.Required(ATTR_DIRECTION): vol.In(list(SPOTIFY_SKIP)), **_ENTRY_FIELD}
)


def _sound_rule(data: dict[str, Any]) -> dict[str, Any]:
    """`custom` means "play a file", which the app refuses from outside: fail with the reason."""
    if (data.get(ATTR_PRESET) or "").strip() == SOUND_PRESET_CUSTOM:
        raise vol.Invalid(
            "custom sounds (a file path) are not available through Switchboard's external API — "
            "use a built-in preset",
            [ATTR_PRESET],
        )
    return data


# `machine_sound_play` acts on the Switchboard MACHINE's own speakers — no connection. The
# optional `target_peer_id` plays it on a paired peer instead (docs/HA.md Commands), where a
# `device` then names an output on THAT machine.
PLAY_SOUND_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional(ATTR_PRESET, default=""): cv.string,
            vol.Optional(ATTR_VOLUME): vol.All(
                vol.Coerce(int), vol.Range(min=0, max=SOUND_VOLUME_MAX)
            ),
            vol.Optional(ATTR_DEVICE, default=""): cv.string,
            vol.Optional(ATTR_TARGET_PEER_ID, default=""): cv.string,
            **_ENTRY_FIELD,
        }
    ),
    _sound_rule,
)


def _num(amount: float) -> str:
    """A number as the app's value grammar reads it: `6`, not `6.0`; `2.5` stays."""
    return f"{amount:g}"


def volume_value(target: str, amount: float | None, unit: str | None) -> str:
    """The command `value` for `set_volume` (docs/HA.md Commands, app 2026-10-21).

    OBS: `-6dB` / `50%` (a bare number would also read as dB, but the suffix says it plainly);
    the OS output: a bare percent (`50`). No amount (an up/down step) = empty, so the app's own
    default step applies (3 dB on OBS, 5 % on the output).
    """
    if amount is None:
        return ""
    if target == VOLUME_SYSTEM_OUTPUT:
        return _num(amount)
    return f"{_num(amount)}%" if unit == UNIT_PERCENT else f"{_num(amount)}dB"


# ha_flash keys forwarded verbatim when supplied (the app defaults anything omitted).
_FLASH_KEYS = (
    ATTR_FLASHES,
    ATTR_COLOR,
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_ON_MS,
    ATTR_OFF_MS,
    ATTR_TRANSITION_MS,
    ATTR_STEPS,
    ATTR_BETWEEN,
)


def _non_admin_allowed(hass: HomeAssistant, entry_id: str) -> bool:
    """Whether a NON-admin caller may use the services for this call (SB-00231).

    Services are domain-wide but the option is per entry, so resolve the instances the call can
    reach: a named `entry_id` reaches only that entry; without one, the target may resolve on ANY
    loaded instance (`_pick`), so EVERY one of them must allow it. Fail closed: nothing loaded or
    an unknown entry id is a no (an admin then gets `_pick`'s own error).
    """
    domain_data = hass.data.get(DOMAIN, {})
    if entry_id:
        coord = domain_data.get(entry_id)
        coords = [coord] if coord is not None else []
    else:
        coords = list(domain_data.values())
    return bool(coords) and all(
        c.entry.options.get(CONF_ALLOW_NON_ADMIN_SERVICES, False) for c in coords
    )


async def _authorize(hass: HomeAssistant, call: ServiceCall) -> None:
    """The ONE permission check every switchboard.* service runs first (SB-00231).

    Same semantics as Home Assistant's `_async_admin_handler`: no user on the context (automations,
    the system; a script started by a user carries that user) → allowed; an unknown user →
    `UnknownUser`; an admin → allowed; any other user → `Unauthorized` unless
    `_non_admin_allowed`.
    """
    user_id = call.context.user_id
    if not user_id:
        return
    user = await hass.auth.async_get_user(user_id)
    if user is None:
        raise UnknownUser(context=call.context)
    if user.is_admin:
        return
    if not _non_admin_allowed(hass, call.data.get(ATTR_ENTRY_ID, "")):
        raise Unauthorized(context=call.context)


def _register(
    hass: HomeAssistant,
    service: str,
    handler: Callable[[ServiceCall], Awaitable[None]],
    schema: vol.Schema | vol.All,
) -> None:
    """Register a switchboard.* service behind `_authorize` — the only way services are added, so
    a new one cannot skip the admin check."""

    async def guarded(call: ServiceCall) -> None:
        await _authorize(hass, call)
        await handler(call)

    hass.services.async_register(DOMAIN, service, guarded, schema=schema)


def _pick(hass: HomeAssistant, target: str, entry_id: str = "") -> tuple[Any, str]:
    """Choose a coordinator + resolve the target to a connection id (or pass through)."""
    domain_data = hass.data.get(DOMAIN, {})
    if entry_id:
        coord = domain_data.get(entry_id)
        if coord is None:
            raise HomeAssistantError(f"no Switchboard config entry with id '{entry_id}'")
        coords = [coord]
    else:
        coords = list(domain_data.values())
    if not coords:
        raise HomeAssistantError("Switchboard is not set up")
    if target:
        ambiguous: ValueError | None = None
        for coord in coords:
            try:
                resolved = coord.resolve_connection_id(target)
            except ValueError as err:
                # Ambiguous label on this instance — remember the actionable message instead of
                # silently posting the raw label as a connection id (an opaque backend 400).
                ambiguous = err
                continue
            if resolved is not None:
                return coord, resolved
        if ambiguous is not None:
            raise HomeAssistantError(str(ambiguous)) from ambiguous
        # Unknown to every instance — treat as a literal sentinel/id on the first one.
        return coords[0], target
    return coords[0], ""


async def _send(coord: Any, payload: dict[str, Any]) -> None:
    try:
        result = await coord.client.send_command(payload)
    except SwitchboardRateLimitError as err:
        # The client already backed off and re-sent (api.RATE_LIMIT_BACKOFF); still throttled means
        # this HA instance really is writing faster than Switchboard's 10/s budget. Say so, and say
        # that nothing ran — a script that loops over a dozen actions should space them out.
        raise HomeAssistantError(
            "Switchboard is rate-limiting this integration (write budget: 10 commands per "
            "second) — the action did NOT run. Space the calls out and try again."
        ) from err
    except SwitchboardApiError as err:
        raise HomeAssistantError(f"Switchboard command failed: {err}") from err
    if not result.get("ok"):
        raise HomeAssistantError(f"Switchboard rejected the command: {result}")


async def _send_explained(
    coord: Any, payload: dict[str, Any], on_400: str, on_403: str | None = None
) -> None:
    """`_send`, with a plain-language reason for the app's refusals of a typed service.

    A `400` from the app (an older build answering an unknown action type, or the action's own
    precondition — an unknown preset, Discord not running) and, when `on_403` is given, a `403` (a
    plugin token missing the action's scope) surface as what to check instead of a bare "HTTP
    400". Everything else is `_send`'s error unchanged.
    """
    try:
        await _send(coord, payload)
    except HomeAssistantError as err:
        cause = err.__cause__
        action_type = payload["action_type"]
        if on_403 is not None and isinstance(cause, SwitchboardAccessError):
            raise HomeAssistantError(
                f"Switchboard refused {action_type}: {cause}. {on_403}"
            ) from cause
        if isinstance(cause, SwitchboardApiError) and "HTTP 400" in str(cause):
            raise HomeAssistantError(
                f"Switchboard refused {action_type}: {cause}. {on_400}"
            ) from cause
        raise


async def _send_alert_control(coord: Any, action_type: str, preset: str) -> None:
    """One alert-preset queue control. The preset rides `action_params.alert_preset` (the app
    resolves an id or a case-insensitive name); blank = every preset, so nothing is sent for it.

    An app older than the alert presets (2026-10-15) answers 400 to the unknown action type, and
    a current one answers 400 to an unknown preset — both are said plainly instead of surfacing
    as a bare "HTTP 400".
    """
    payload: dict[str, Any] = {"action_type": action_type, "value": ""}
    if preset:
        payload["action_params"] = {"alert_preset": preset}
    await _send_explained(
        coord,
        payload,
        "Check the alert preset's name or id — or update Switchboard: alert-preset controls need "
        "the app from 2026-10-15 or newer.",
    )


# The 2026-10-21 machine controls' refusals, said plainly (docs/HA.md Commands).
_NEEDS_2026_10_21 = "or update Switchboard: this needs the app from 2026-10-21 or newer."
DISCORD_400 = (
    "Is the Discord desktop app running on that machine, with Switchboard's Discord voice "
    f"controls connected (the Voice card on its Discord view)? — {_NEEDS_2026_10_21}"
)
DISCORD_403 = (
    "The token needs the `discord_voice` scope: a plugin token paired before 2026-10-21 lacks "
    "it — tick it on the plugin's card in Switchboard, or use the global External API token."
)
MACHINE_AUDIO_403 = (
    "The token needs the opt-in `machine_audio` scope (Switchboard 2026-11-04 moved the system "
    "volume off `machine_control`; playing a sound needs it too since 2026-11-08): tick 'Control "
    "system volume and sounds' on the plugin's card in Switchboard, or use the global External "
    "API token."
)
SOUND_400 = (
    "Check the preset name and the output device — `machine_sound_play` needs Switchboard "
    "2026-11-08 or newer."
)
VOLUME_400 = (
    "Check the OBS input name and connection, or that the output device has a software volume "
    f"(HDMI / DisplayPort outputs often have none) — {_NEEDS_2026_10_21}"
)
SPOTIFY_400 = (
    "Is Spotify connected in Switchboard (or playing on that machine)? — " + _NEEDS_2026_10_21
)


def async_register_services(hass: HomeAssistant) -> None:
    """Register domain services (called once from async_setup; guarded for safety)."""
    if hass.services.has_service(DOMAIN, SERVICE_RUN_ACTION):
        return

    async def handle_run_action(call: ServiceCall) -> None:
        peer_id = call.data[ATTR_TARGET_PEER_ID].strip()
        target = call.data[ATTR_TARGET]
        if peer_id or target == AUTO_ACCOUNT:
            # A peer's target is a connection on the PEER, which this instance's labels know
            # nothing about — resolving it here could swap in a same-named LOCAL connection's id;
            # "auto" is the Auto-account sentinel, never a label. Send either verbatim; the
            # machine that runs the action validates it.
            coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
            target_id = target
        else:
            coord, target_id = _pick(hass, target, call.data[ATTR_ENTRY_ID])
        params: dict[str, Any] = dict(call.data[ATTR_ACTION_PARAMS])
        if route := call.data.get(ATTR_DISCORD_ROUTE, "").strip():
            params[ATTR_DISCORD_ROUTE] = route
        account = call.data.get(ATTR_TWITCH_ACCOUNT, "").strip()
        if account and account != AUTO_ACCOUNT:
            # An absent twitch_account already means the Auto account, so Auto is omitted. A
            # local label resolves to its id like every other target; a peer's is sent verbatim.
            if not peer_id:
                try:
                    account = coord.resolve_connection_id(account, "twitch") or account
                except ValueError as err:
                    raise HomeAssistantError(str(err)) from err
            params[ATTR_TWITCH_ACCOUNT] = account
        multi_live = call.data.get(ATTR_MULTI_LIVE, "default")
        if multi_live != "default":
            params[ATTR_MULTI_LIVE] = multi_live
        payload: dict[str, Any] = {
            "action_type": call.data[ATTR_ACTION_TYPE],
            "target_connection_id": target_id,
            "value": call.data[ATTR_VALUE],
            "action_params": params,
        }
        if peer_id:
            payload["target_peer_id"] = peer_id
        await _send(coord, payload)

    async def handle_obs_scene_set(call: ServiceCall) -> None:
        coord, target_id = _pick(hass, call.data[ATTR_TARGET], call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {
                "action_type": "obs_scene_set",
                "target_connection_id": target_id,
                "value": call.data[ATTR_SCENE],
            },
        )

    async def handle_apply_scene_stream_info(call: ServiceCall) -> None:
        coord, target_id = _pick(hass, call.data[ATTR_TARGET], call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {
                "action_type": "twitch_stream_info_apply",
                "target_connection_id": target_id,
                "value": "",
            },
        )

    async def handle_go_live(call: ServiceCall) -> None:
        coord, account_id = _pick(hass, call.data[ATTR_ACCOUNT_ID], call.data[ATTR_ENTRY_ID])
        payload: dict[str, Any] = {
            "action_type": "twitch_go_live",
            "target_connection_id": account_id,
            "value": "",
        }
        if obs := call.data[ATTR_OBS_ID]:
            # Label-or-id like every other target; an unknown value passes through unchanged for
            # the app to validate. Omitted entirely → no action_params, so the app resolves its
            # default local OBS (docs/HA.md: both target keys absent = the default local OBS).
            try:
                resolved = coord.resolve_connection_id(obs, "obs")
            except ValueError as err:
                raise HomeAssistantError(str(err)) from err
            payload["action_params"] = {"obs_id": resolved or obs}
        await _send(coord, payload)

    async def handle_overlay_alert(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {"action_type": "overlay_alert_show", "value": call.data[ATTR_TEXT]},
        )

    async def handle_set_machine_state(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {"action_type": "machine_state_set", "value": call.data[ATTR_STATE]},
        )
        coord.schedule_afk_refresh()

    async def handle_set_variable(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {
                "action_type": "var_set",
                "value": call.data[ATTR_VALUE],
                "action_params": {"variable": call.data[ATTR_VARIABLE]},
            },
        )

    async def handle_add_to_variable(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {
                "action_type": "var_add",
                # Switchboard parses the amount itself; send it as the plain number it is.
                "value": str(call.data[ATTR_AMOUNT]),
                "action_params": {"variable": call.data[ATTR_VARIABLE]},
            },
        )

    async def handle_light_flash(call: ServiceCall) -> None:
        coord, target_id = _pick(hass, call.data[ATTR_TARGET], call.data[ATTR_ENTRY_ID])
        if not target_id:
            # The HA connection is optional in the service: with one configured (or one flagged
            # default) the app's own smart-default applies, so resolve it here for a zero-click
            # call and only complain when the choice is genuinely ambiguous.
            target_id = coord.default_id("home_assistant") or ""
            if not target_id:
                raise HomeAssistantError(
                    "no default Home Assistant connection in Switchboard — pass `target` with "
                    "the connection label or id"
                )
        flash = {ATTR_ENTITY_ID: call.data[ATTR_ENTITY_ID]}
        flash.update({k: call.data[k] for k in _FLASH_KEYS if k in call.data})
        await _send(
            coord,
            {
                "action_type": "ha_light_flash",
                "target_connection_id": target_id,
                "value": "",
                "action_params": {"ha_flash": flash},
            },
        )

    async def handle_afk_snooze(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {"action_type": "afk_snooze", "value": str(call.data[ATTR_SECONDS])},
        )
        coord.schedule_afk_refresh()

    async def handle_set_input_overlay_visible(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        action = {
            "true": "input_overlay_show",
            "false": "input_overlay_hide",
            "toggle": "input_overlay_toggle",
        }[call.data[ATTR_VISIBLE]]
        await _send(coord, {"action_type": action, "value": ""})

    async def handle_set_now_playing_overlay_visible(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        action = {
            "true": "overlay_now_playing_show",
            "false": "overlay_now_playing_hide",
            "toggle": "overlay_now_playing_toggle",
        }[call.data[ATTR_VISIBLE]]
        await _send(coord, {"action_type": action, "value": ""})

    async def handle_set_input_overlay_plate(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send(
            coord,
            {"action_type": "input_overlay_plate_set", "value": call.data[ATTR_PLATE]},
        )

    async def handle_afk_reset_idle(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send(coord, {"action_type": "afk_reset_idle", "value": ""})
        coord.schedule_afk_refresh()

    def make_alert_handler(action_type: str) -> Callable[[ServiceCall], Awaitable[None]]:
        async def handle_alert_control(call: ServiceCall) -> None:
            coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
            await _send_alert_control(coord, action_type, call.data[ATTR_PRESET].strip())

        return handle_alert_control

    async def handle_discord_voice(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        # No connection: the machine's own Discord client (docs/HA.md — send the target blank).
        payload: dict[str, Any] = {
            "action_type": DISCORD_VOICE_ACTIONS[call.data[ATTR_ACTION]],
            "target_connection_id": "",
            "value": call.data.get(ATTR_MODE, ""),
        }
        if peer_id := call.data[ATTR_TARGET_PEER_ID].strip():
            payload["target_peer_id"] = peer_id
        await _send_explained(coord, payload, DISCORD_400, DISCORD_403)

    async def handle_set_volume(call: ServiceCall) -> None:
        target, mode = call.data[ATTR_TARGET], call.data[ATTR_MODE]
        peer_id = call.data[ATTR_TARGET_PEER_ID].strip()
        value = volume_value(target, call.data.get(ATTR_AMOUNT), call.data.get(ATTR_UNIT))
        payload: dict[str, Any]
        if target == VOLUME_OBS_INPUT:
            connection = call.data[ATTR_CONNECTION].strip()
            if peer_id:
                # A peer's OBS is named by ITS id — never swap in a same-named local one.
                coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
                conn_id = connection
            else:
                # Blank = the app's default OBS (docs/HA.md: blank target = default connection).
                coord, conn_id = _pick(hass, connection, call.data[ATTR_ENTRY_ID])
            payload = {
                "action_type": f"obs_audio_volume_{mode}",
                "target_connection_id": conn_id,
                "value": value,
                "action_params": {"input": call.data[ATTR_INPUT].strip()},
            }
        else:
            coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
            payload = {
                "action_type": f"machine_audio_volume_{mode}",
                "target_connection_id": "",
                "value": value,
            }
            if device := call.data[ATTR_DEVICE].strip():
                # Absent = the default output; an id names a device on the machine that runs it.
                payload["action_params"] = {"audio_device": device}
        if peer_id:
            payload["target_peer_id"] = peer_id
        # A 403 on the OS output = a plugin token without the opt-in `machine_audio` scope; on an
        # OBS input it is an ACL / `obs_control` refusal, which `_send` already words.
        on_403 = MACHINE_AUDIO_403 if target != VOLUME_OBS_INPUT else None
        await _send_explained(coord, payload, VOLUME_400, on_403)

    async def handle_spotify_skip(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        await _send_explained(
            coord,
            {
                "action_type": SPOTIFY_SKIP[call.data[ATTR_DIRECTION]],
                # The contract's Spotify sentinel (docs/HA.md Commands, the spotify_* rows).
                "target_connection_id": "spotify",
                "value": "",
            },
            SPOTIFY_400,
        )

    async def handle_play_sound(call: ServiceCall) -> None:
        coord, _ = _pick(hass, "", call.data[ATTR_ENTRY_ID])
        preset = call.data[ATTR_PRESET].strip()
        sound: dict[str, Any] = {}
        if preset:
            sound["preset"] = preset
        if (volume := call.data.get(ATTR_VOLUME)) is not None:
            sound["volume"] = volume
        if device := call.data[ATTR_DEVICE].strip():
            # Absent = the default output; a name/id names an output on the machine that plays it.
            sound["sink"] = device
        # No connection: the machine's own speakers (docs/HA.md — send the target blank). An
        # empty `sound` is the app's default blip at the base volume.
        payload: dict[str, Any] = {
            "action_type": "machine_sound_play",
            "target_connection_id": "",
            "value": "",
            "action_params": {"sound": sound},
        }
        if peer_id := call.data[ATTR_TARGET_PEER_ID].strip():
            payload["target_peer_id"] = peer_id
        # A 403 = a plugin token without the opt-in `machine_audio` scope.
        await _send_explained(coord, payload, SOUND_400, MACHINE_AUDIO_403)

    for service, action_type in ALERT_CONTROLS.items():
        _register(hass, service, make_alert_handler(action_type), ALERT_CONTROL_SCHEMA)

    _register(hass, SERVICE_RUN_ACTION, handle_run_action, RUN_ACTION_SCHEMA)
    _register(hass, SERVICE_OBS_SCENE_SET, handle_obs_scene_set, OBS_SCENE_SET_SCHEMA)
    _register(
        hass,
        SERVICE_APPLY_SCENE_STREAM_INFO,
        handle_apply_scene_stream_info,
        APPLY_SCENE_STREAM_INFO_SCHEMA,
    )
    _register(hass, SERVICE_GO_LIVE, handle_go_live, GO_LIVE_SCHEMA)
    _register(hass, SERVICE_OVERLAY_ALERT, handle_overlay_alert, OVERLAY_ALERT_SCHEMA)
    _register(hass, SERVICE_SET_MACHINE_STATE, handle_set_machine_state, SET_MACHINE_STATE_SCHEMA)
    _register(hass, SERVICE_SET_VARIABLE, handle_set_variable, SET_VARIABLE_SCHEMA)
    _register(hass, SERVICE_ADD_TO_VARIABLE, handle_add_to_variable, ADD_TO_VARIABLE_SCHEMA)
    _register(hass, SERVICE_LIGHT_FLASH, handle_light_flash, LIGHT_FLASH_SCHEMA)
    _register(hass, SERVICE_AFK_SNOOZE, handle_afk_snooze, AFK_SNOOZE_SCHEMA)
    _register(hass, SERVICE_AFK_RESET_IDLE, handle_afk_reset_idle, AFK_RESET_IDLE_SCHEMA)
    _register(
        hass,
        SERVICE_SET_INPUT_OVERLAY_VISIBLE,
        handle_set_input_overlay_visible,
        SET_INPUT_OVERLAY_VISIBLE_SCHEMA,
    )
    _register(
        hass,
        SERVICE_SET_NOW_PLAYING_OVERLAY_VISIBLE,
        handle_set_now_playing_overlay_visible,
        SET_INPUT_OVERLAY_VISIBLE_SCHEMA,
    )
    _register(
        hass,
        SERVICE_SET_INPUT_OVERLAY_PLATE,
        handle_set_input_overlay_plate,
        SET_INPUT_OVERLAY_PLATE_SCHEMA,
    )
    _register(hass, SERVICE_DISCORD_VOICE, handle_discord_voice, DISCORD_VOICE_SCHEMA)
    _register(hass, SERVICE_SET_VOLUME, handle_set_volume, SET_VOLUME_SCHEMA)
    _register(hass, SERVICE_SPOTIFY_SKIP, handle_spotify_skip, SPOTIFY_SKIP_SCHEMA)
    _register(hass, SERVICE_PLAY_SOUND, handle_play_sound, PLAY_SOUND_SCHEMA)
