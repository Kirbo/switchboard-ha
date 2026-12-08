"""Contract guard against `docs/HA.md` in the Switchboard app repo.

The failure this file exists to prevent: an event or `/api/state` field is renamed upstream, the
consumer keeps reading the old key, and a sensor silently freezes at its last value (exactly what
once froze the AFK sensor). The app pins its side with a test over `events.rs`; this pins ours.

`DOCUMENTED_EVENTS` mirrors the contract's **Full event reference** verbatim, one representative
frame per type. Every one of them must be swallowed without raising, and the ones that back an
entity must actually move state. When the contract gains an event, add it here first.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.switchboard.coordinator import (
    SwitchboardData,
    _apply_afk,
    _is_resync,
    _state_from_snapshot,
)

# --- docs/HA.md "Full event reference" -----------------------------------------------------
CID = "11111111-1111-1111-1111-111111111111"
ALERT_PRESET = "44444444-4444-4444-4444-444444444444"

DOCUMENTED_EVENTS: list[dict[str, Any]] = [
    {"type": "obs_connection", "connection_id": CID, "connected": True},
    {"type": "obs_reconnecting", "connection_id": CID},
    {
        "type": "obs_scene_changed",
        "connection_id": CID,
        "scene": "Gaming",
        "scene_uuid": "obs-scene-uuid",
    },
    {
        "type": "obs_scene_renamed",
        "connection_id": CID,
        "scene_uuid": "obs-scene-uuid",
        "old_name": "Game",
        "new_name": "Gaming",
    },
    {"type": "obs_scenes_changed", "connection_id": CID, "scenes": ["Gaming", "Starting soon"]},
    {"type": "obs_stream_state", "connection_id": CID, "active": True, "state": "started"},
    {"type": "obs_record_state", "connection_id": CID, "active": False, "state": "stopped"},
    {"type": "obs_delay_changed", "connection_id": CID, "secs": 150},
    {"type": "obs_launched_local", "outcome": "launched"},
    {
        "type": "stream_delay_changed",
        "connection_id": CID,
        "label": "Streaming",
        "enabled": True,
        "seconds": 150,
        "restarting": False,
        "peer_id": None,
    },
    {"type": "home_assistant_connection", "connection_id": CID, "connected": False},
    # `error` is a scrubbed, short display text (2026-11-12): placeholders for URLs, hosts and
    # token-shaped words, at most 160 characters. Nothing parses it.
    {
        "type": "home_assistant_reconnecting",
        "connection_id": CID,
        "error": "error sending request for url (<url>): <host> refused",
    },
    {
        "type": "home_assistant_state_changed",
        "connection_id": CID,
        "entity_id": "binary_sensor.studio_door",
        "state": "on",
        "from_state": "off",
        "friendly_name": "Studio Door",
    },
    {"type": "machine_state_changed", "state": "afk", "source": "External API"},
    # 2026-11-08: this machine's node role changed ("broadcaster" | "source") — no entity reads it.
    {"type": "node_role_changed", "role": "broadcaster"},
    {"type": "variable_changed", "name": "deaths", "value": "5", "deleted": False},
    {"type": "overlay_countdown", "ends_at_ms": 1700000000000, "label": "Starting soon"},
    {
        "type": "input_overlay_visibility",
        "visible": False,
        "auto_show_at_ms": 1700000300000,
        "source": "OpenDeck",
    },
    # 2026-12-08: the now-playing overlays' show / hide switch.
    {"type": "overlay_now_playing_visibility", "visible": False, "source": "rule"},
    {"type": "decision_waiting_changed", "waiting": True, "needs": ["plugin_pair"]},
    {"type": "hotkey_pressed", "combo": "KEY_LEFTCTRL+KEY_M"},
    {"type": "obs_disk_space", "connection_id": CID, "free_mb": 12698, "low": True},
    {"type": "obs_stream_stalled", "connection_id": CID, "seconds": 17, "restarted": True},
    {"type": "obs_frozen", "connection_id": CID, "frozen": True},
    # 2026-11-11: the hidden screen capture's repair chain. `stuck` / `recovered` move the
    # instance's `capture_stuck`; a step's `fixed` / `failed` is for the bus only.
    {
        "type": "obs_capture_repair",
        "connection_id": CID,
        "input": "macOS Screen Capture",
        "step": "wake_display",
        "outcome": "stuck",
        "render_lag_pct": 14.2,
    },
    # 2026-11-12: a machine with no display to wake goes from a failed `reapply` straight to
    # `stuck`, which then names `reapply`.
    {
        "type": "obs_capture_repair",
        "connection_id": CID,
        "input": "macOS Screen Capture",
        "step": "reapply",
        "outcome": "stuck",
        "render_lag_pct": 31.0,
    },
    {
        "type": "action_skipped",
        "rule_id": "rule-1",
        "action_type": "discord_webhook_send",
        "reason": "route_unmapped",
        "account": "KirboAlt",
        "route": "Clips",
        "source": None,
    },
    {
        "type": "discord_routes_changed",
        "state": {
            "routes": [{"id": "route-1", "name": "Clips", "seeded": True}],
            "groups": [
                {
                    "id": "group-1",
                    "name": "Kirbo's server",
                    "members": [CID],
                    "map": [{"route_id": "route-1", "connection_id": CID}],
                    "twitch_accounts": [CID],
                }
            ],
        },
    },
    {
        "type": "twitch_clip_created",
        "connection_id": CID,
        "clip_id": "SomeClipSlug",
        "url": "https://clips.twitch.tv/SomeClipSlug",
        "edit_url": "https://clips.twitch.tv/SomeClipSlug/edit",
        "source": "OpenDeck",
    },
    {
        "type": "obs_input_mute_changed",
        "connection_id": CID,
        "input": "Mic/Aux",
        "muted": True,
    },
    {
        "type": "obs_sources_changed",
        "connection_id": CID,
        "sources": [
            {
                "name": "Mic/Aux",
                "kind": "pulse_input_capture",
                "class": "audio",
                "muted": True,
                "visible": None,
            },
            {
                "name": "Webcam",
                "kind": "v4l2_input",
                "class": "visual",
                "muted": None,
                "visible": True,
            },
        ],
    },
    {
        "type": "obs_source_visibility_changed",
        "connection_id": CID,
        "source": "Webcam",
        "visible": False,
    },
    {
        "type": "app_detect_changed",
        "focused": "steam_app_599140",
        "watched_focused": True,
        "running": ["steam_app_599140"],
        "watched_running": True,
    },
    {
        "type": "twitch_stream_status",
        "connection_id": CID,
        "live": True,
        "title": "Stream",
        "category_id": "509658",
        "category_name": "Just Chatting",
        "box_art_url": "https://example.invalid/box.png",
        "started_at_ms": 1700000000000,
    },
    {
        "type": "twitch_category_updated",
        "connection_id": CID,
        "game_id": "509658",
        "game_name": "Just Chatting",
    },
    {"type": "twitch_chatters_updated", "connection_id": CID, "watching": 42, "chatters": 7},
    {"type": "twitch_audience_totals", "connection_id": CID, "followers": 1234, "subs": 56},
    {
        "type": "twitch_event",
        "connection_id": CID,
        "kind": "twitch_follow",
        "fields": [["follower", "name"]],
    },
    {
        "type": "twitch_go_live",
        "connection_id": CID,
        "label": "Main",
        "login": "kirbownd",
        "obs_target": "Streaming PC",
    },
    {"type": "twitch_stream_target_restored", "obs_connection_id": CID, "restored_to": "Main"},
    {
        "type": "twitch_moderation",
        "connection_id": CID,
        "action": "twitch_user_ban",
        "target_login": "fresh_account_42",
        "target_user_id": "123456789",
        "dry_run": True,
        "ok": True,
        "error": None,
        "reason": "account 3 days old",
        "duration_secs": None,
        "rule_id": CID,
    },
    {
        "type": "twitch_moderation_paused",
        "connection_id": CID,
        "rule_id": CID,
        "rule_name": "New-account guard",
        "limit": 10,
        "window_secs": 60,
    },
    {"type": "spotify_now_playing", "now": {"playing": True, "title": "T", "artist": "A"}},
    {"type": "spotify_song_changed", "now": {"title": "T", "artist": "A", "art_url": "u"}},
    {"type": "spotify_playlist_changed", "now": {"title": "T", "artist": "A", "playlist": "Mix"}},
    {"type": "spotify_playback_started", "now": {"title": "T", "artist": "A"}},
    # 2026-12-08: playback moved to another Spotify Connect device — no entity reads it.
    {
        "type": "spotify_device_changed",
        "device": "Kirbo-PC",
        "device_type": "Computer",
        "previous": "Living room",
    },
    {"type": "spotify_playback_paused", "now": {"title": "T", "artist": "A"}},
    {"type": "spotify_playback_stopped"},
    {
        "type": "spotify_song_liked",
        "track": "Nightcall",
        "artist": "Kavinsky",
        "url": "u",
        "art_url": "a",
        "liked": True,
        "source": "OpenDeck",
    },
    {
        "type": "spotify_playlist_track_added",
        "track": "Nightcall",
        "artist": "Kavinsky",
        "playlist": "Stream 2026",
        "playlist_url": "u",
        "added": True,
        "source": "OpenDeck",
    },
    {
        "type": "twitch_chat_command",
        "connection_id": CID,
        "channel": "kirbownd",
        "command": "!so",
        "args": "@yarrow_pixelz",
        "login": "mothlamp_99",
        "name": "mothlamp_99",
        "is_broadcaster": False,
        "is_mod": True,
        "is_sub": True,
    },
    # `twitch_chat_message` (2026-09-04): the ONE event that is redacted rather than withheld.
    # `author`/`text` are `null` unless the streamer runs `twitch_chat_event_detail = full` AND the
    # consumer holds `read_events_sensitive` — a consumer reading them as `str` is the bug
    # SB-E-034 warns about. Both forms are here so `_apply` is exercised against each.
    {
        "type": "twitch_chat_message",
        "connection_id": CID,
        "channel": "kirbownd",
        "author": None,
        "text": None,
        "action": False,
        "first": False,
    },
    {
        "type": "twitch_chat_message",
        "connection_id": CID,
        "channel": "kirbownd",
        "author": "mothlamp_99",
        "text": "hello chat",
        "action": False,
        "first": True,
    },
    {
        "type": "obs_stream_health",
        "connection_id": CID,
        "healthy": False,
        "dropped_pct": 4.2,
        "congestion": 0.61,
        "render_lag_pct": 0.0,
        "encode_lag_pct": 0.0,
        "reconnecting": False,
    },
    {
        "type": "insights_session_ended",
        "connection_id": CID,
        "session_id": CID,
        "started_at": 1756500000,
        "ended_at": 1756513320,
        "duration_secs": 13320,
        "peak_viewers": 42,
        "avg_viewers": 31,
        "peak_chatters": 17,
        "avg_chatters": 9,
        "followers_gained": 9,
        "subs_gained": 2,
        "msgs": 812,
        "unique_chatters": 90,
        "raids": 1,
        "bits": 500,
        "clips": 3,
        "categories": "Cyberpunk 2077",
    },
    {"type": "overlay_alert", "text": "KirboWned just followed!"},
    # Redacted form (2026-09-02): a consumer without `read_events_sensitive` gets the SAME frame
    # with that one field emptied — no new field, nothing absent, just "". See
    # `test_redacted_frames_keep_their_shape`.
    {"type": "overlay_alert", "text": ""},
    # docs/HA.md "Alert presets" (2026-10-15, additive): a PRESET's alert starting on screen
    # carries the preset/kind/variant/test fields on top of `text`; the bare form above is
    # unchanged.
    {
        "type": "overlay_alert",
        "text": "3 new followers: mothlamp_99, rivet_fox, quietstorm",
        "preset_id": ALERT_PRESET,
        "kind": "twitch_follow",
        "variant_id": "variant-1",
        "test": False,
    },
    {
        "type": "alert_queue_changed",
        "preset_id": ALERT_PRESET,
        "name": "Main alerts",
        "paused": False,
        "queued": 3,
        "dropped": 0,
        "merged": 14,
        "showing": "twitch_raid",
    },
    # A deleted preset's last frame: everything zero/false/null and an EMPTY name.
    {
        "type": "alert_queue_changed",
        "preset_id": ALERT_PRESET,
        "name": "",
        "paused": False,
        "queued": 0,
        "dropped": 0,
        "merged": 0,
        "showing": None,
    },
    # docs/HA.md (2026-11-05, additive): a refresh signal — one list of the Overlays view changed.
    {"type": "overlay_presets_changed", "kind": "alerts"},
    # docs/HA.md (2026-11-07, additive): a refresh signal — one part of a scene's setup changed.
    {"type": "scene_setup_changed", "obs_connection_id": CID, "part": "delay"},
    {"type": "mesh_identity_reset", "fingerprint": "4c9f84bb"},
    {"type": "peer_lifecycle", "peer_id": CID, "name": "Gaming", "state": "restarting"},
    {"type": "peer_reachability", "peer_id": CID, "name": "Gaming", "online": True},
    {
        "type": "peer_state_changed",
        "peer_id": CID,
        "obs": [
            {
                "id": CID,
                "label": "OBS",
                "connected": True,
                "streaming": True,
                "recording": False,
                "current_scene": "Gaming",
                "stream_started_ms": 1700000000000,
                "stream_delay_secs": None,
                "go_live_ok": True,
            }
        ],
        "connections": [
            {"id": CID, "integration": "twitch", "label": "KirboWned", "is_default": True}
        ],
        # 2026-10: the peer's Discord route names; null = its snapshot predates routes.
        "discord_routes": ["Clips", "Moderation"],
        # 2026-11-08: the peer's node role; null = the peer predates roles.
        "node_role": "broadcaster",
    },
    {"type": "opendeck_connection", "plugin_id": CID, "name": "Deck", "connected": True},
    {"type": "plugin_paired", "name": "Deck"},
    {"type": "plugin_removed", "name": "Deck"},
    {
        "type": "rule_fired",
        "rule_id": CID,
        "name": "Raid lights",
        "action_type": "ha_light_flash",
        "target": "light.studio_key",
        "value": "",
        "actions": 3,
        "ok": True,
        "log_ui": True,
    },
    {
        "type": "rule_action_queued",
        "rule_id": CID,
        "rule_name": "Delay on",
        "action_type": "obs_delay_set",
        "peer_id": CID,
        "peer_name": "Gaming",
        "error": "peer rpc failed",
    },
    {
        "type": "rule_action_delivered",
        "rule_id": CID,
        "rule_name": "Delay on",
        "action_type": "obs_delay_set",
        "peer_id": CID,
        "peer_name": "Gaming",
        "attempts": 3,
    },
    {
        "type": "rule_action_failed",
        "rule_id": CID,
        "rule_name": "Delay on",
        "action_type": "obs_delay_set",
        "peer_id": CID,
        "peer_name": "Gaming",
        "reason": "expired",
    },
    # 2026-11-11: `reason` gained the code `peer_removed` (the peer's pairing ended and the
    # action was dropped undelivered). An open set: no entity reads it.
    {
        "type": "rule_action_failed",
        "rule_id": CID,
        "rule_name": "Delay on",
        "action_type": "obs_delay_set",
        "peer_id": CID,
        "peer_name": "Gaming",
        "reason": "peer_removed",
    },
    # 2026-11-12: actions that leave the queue together are ONE event carrying their `count`
    # (present only above one; the ids then name the first of them), and `reason` gained the
    # code `queue_full` (at most 100 actions wait for one peer).
    {
        "type": "rule_action_failed",
        "rule_id": CID,
        "rule_name": "Delay on",
        "action_type": "obs_delay_set",
        "peer_id": CID,
        "peer_name": "Gaming",
        "reason": "peer_removed",
        "count": 7,
    },
    {
        "type": "rule_action_failed",
        "rule_id": CID,
        "rule_name": "Delay on",
        "action_type": "obs_delay_set",
        "peer_id": CID,
        "peer_name": "Gaming",
        "reason": "queue_full",
    },
    # `value` populated: what a consumer HOLDING `read_events_sensitive` sees when the rule
    # rendered it from a sensitive trigger. Without the scope the same frame arrives with
    # `value: ""` (the documented example above) — see `test_redacted_frames_keep_their_shape`.
    {
        "type": "rule_fired",
        "rule_id": CID,
        "name": "Raid lights",
        "action_type": "ha_light_flash",
        "target": "light.studio_key",
        "value": "mothlamp_99 raided with 42",
        "actions": 3,
        "ok": True,
        "log_ui": True,
    },
    {"type": "rule_events_dropped", "count": 3},
    {
        "type": "external_command",
        "source": "OpenDeck",
        "action_type": "obs_scene_set",
        "target": CID,
        "value": "Gaming",
    },
    # Two more `source` shapes reach the same event (2026-09-02, additive — no new type, no new
    # field): a `switchboard://` deep link the operator approved on that machine, and an action a
    # paired peer forwarded over the mesh. A consumer keying on `source` must tolerate both.
    {
        "type": "external_command",
        "source": "Deep link",
        "action_type": "obs_scene_set",
        "target": CID,
        "value": "Gaming",
    },
    {
        "type": "external_command",
        "source": "Peer Gaming",
        "action_type": "obs_scene_set",
        "target": CID,
        "value": "Gaming",
    },
    {
        "type": "external_command_failed",
        "source": "OpenDeck",
        "action_type": "twitch_go_live",
        "target": CID,
        "error": "twitch_go_live: refusing to send the stream key to OBS at 192.0.2.56",
    },
    {"type": "opendeck_event", "source": "opendeck", "fields": [["button", "scene_1"]]},
    {"type": "navigate_to_view", "view": "settings", "anchor": "gpu", "source": "OpenDeck"},
    # docs/HA.md "Connection status" (2026-10-18, additive): one whole row, replaced by key; and a
    # row leaving the registry.
    {
        "type": "connection_status_changed",
        "entry": {
            "key": f"obs/connection/{CID}",
            "integration": "obs",
            "component": "connection",
            "connection_id": CID,
            "subject": None,
            "label": None,
            "state": "reconnecting",
            "since_ms": 1760800000000,
            "last_error": "connect timed out",
            "last_error_ms": 1760800000000,
            "drops": 2,
            "reconnects": 1,
            "crashes": 0,
            "queued": None,
            "counted": True,
        },
    },
    {"type": "connection_status_removed", "key": "twitch/chat/somechannel"},
    # docs/HA.md "Connection status" → `discord/rpc/local` (2026-10-21): the local Discord
    # client's session row (component `rpc`, no connection id).
    {
        "type": "connection_status_changed",
        "entry": {
            "key": "discord/rpc/local",
            "integration": "discord",
            "component": "rpc",
            "connection_id": None,
            "subject": "local",
            "label": None,
            "state": "disabled",
            "since_ms": 1760800000000,
            "last_error": None,
            "last_error_ms": None,
            "drops": 0,
            "reconnects": 0,
            "crashes": 0,
            "queued": None,
            "counted": True,
        },
    },
    # docs/HA.md `discord_voice_channel_changed` / `discord_voice_settings_changed` (2026-10-21).
    # The channel event as a `read_events_sensitive` holder sees it, as everyone else sees it
    # (names nulled — redacted, not withheld), a call (no guild) and a leave.
    {
        "type": "discord_voice_channel_changed",
        "channel_id": "100000000000000001",
        "channel_name": "Stream lounge",
        "guild_id": "200000000000000002",
        "guild_name": "Kirbo's server",
        "call_kind": "server",
        "previous_channel_id": None,
        "previous_channel_name": None,
    },
    {
        "type": "discord_voice_channel_changed",
        "channel_id": "100000000000000001",
        "channel_name": None,
        "guild_id": "200000000000000002",
        "guild_name": None,
        "call_kind": "server",
        "previous_channel_id": None,
        "previous_channel_name": None,
    },
    {
        "type": "discord_voice_channel_changed",
        "channel_id": "100000000000000003",
        "channel_name": None,
        "guild_id": None,
        "guild_name": None,
        "call_kind": "dm",
        "previous_channel_id": "100000000000000001",
        "previous_channel_name": "Stream lounge",
    },
    {
        "type": "discord_voice_channel_changed",
        "channel_id": None,
        "channel_name": None,
        "guild_id": None,
        "guild_name": None,
        "call_kind": None,
        "previous_channel_id": "100000000000000003",
        "previous_channel_name": None,
    },
    {
        "type": "discord_voice_settings_changed",
        "mute": True,
        "deaf": False,
        "input_mode": "voice_activity",
        "previous_mute": False,
        "previous_deaf": False,
        "previous_input_mode": "voice_activity",
    },
]

# docs/HA.md "Event stream" → "resync" (app 2026-10-13) — verbatim. NOT an event (it concerns one
# socket), so it is deliberately absent from DOCUMENTED_EVENTS; tests/test_resync.py drives it.
RESYNC_FRAME: dict[str, Any] = {"type": "resync"}


def test_the_resync_frame_is_outside_the_event_reference() -> None:
    assert all(f["type"] != RESYNC_FRAME["type"] for f in DOCUMENTED_EVENTS)
    assert _is_resync(RESYNC_FRAME)
    assert not _is_resync({"type": "resynced"})
    assert not _is_resync(["resync"])


# docs/HA.md "Connections & current state" — the full `ApiState` example.
API_STATE: dict[str, Any] = {
    "obs": [
        {
            "id": CID,
            "label": "Home OBS",
            "connected": True,
            "streaming": True,
            "recording": False,
            "current_scene": "Gaming",
            "stream_started_ms": 1700000000000,
            "stream_delay_secs": 20,
            "go_live_ok": True,
            "frozen": False,
            # 2026-11-12: the hidden screen capture is dead and the repair gave up.
            "capture_stuck": True,
        }
    ],
    "spotify": "playing",
    "afk": False,
    # 2026-11-08: this machine's node role — tolerated, no entity reads it.
    "node_role": "source",
    "seq": 1756800000123,
    "spotify_now": {
        "playing": True,
        "title": "Song",
        "artist": "Artist",
        "featuring": "Guest",
        "album": "Album",
        "playlist": "My Mix",
        "playlist_url": "https://example.invalid/pl",
        "art_url": "https://example.invalid/art",
        "url": "https://example.invalid/track",
        "up_next_title": "Next",
        "up_next_artist": "Other",
        "position_ms": 45000,
        "duration_ms": 180000,
        "updated_at_ms": 1700000000000,
        "enriching": False,
        "direction": "next",
    },
    "twitch": [
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "label": "Main",
            "live": True,
            "viewers": 42,
            "chatters": 7,
            "title": "Stream",
            "category_id": "509658",
            "category_name": "Just Chatting",
            "box_art_url": "https://example.invalid/box.png",
            "started_at_ms": 1700000000000,
            "followers": 1234,
            "subs": 56,
        }
    ],
    "machine_state": "active",
    "apps": {
        "focused": "steam_app_599140",
        "running": ["steam_app_599140"],
        "watched_focused": True,
        "watched_running": False,
    },
    "variables": {"deaths": "3", "mode": "gaming"},
    "input_overlay_visible": False,
    "input_overlay_auto_show_at_ms": 1700000300000,
    "overlay_now_playing_visible": False,
    "decision_waiting": {"waiting": True, "needs": ["plugin_pair"]},
    "obs_sources": {
        CID: [
            {
                "name": "Mic/Aux",
                "kind": "pulse_input_capture",
                "class": "audio",
                "muted": True,
                "visible": None,
            },
            {
                "name": "Webcam",
                "kind": "v4l2_input",
                "class": "visual",
                "muted": None,
                "visible": True,
            },
            {
                "name": "Now playing",
                "kind": "browser_source",
                "class": "both",
                "muted": False,
                "visible": False,
            },
        ]
    },
    # docs/HA.md "Alert presets" (2026-10-15, additive; `{}` with no preset, absent on older apps).
    "alerts": {
        ALERT_PRESET: {
            "name": "Main alerts",
            "queued": 3,
            "paused": False,
            "showing": "twitch_raid",
            "dropped": 0,
            "merged": 14,
        }
    },
    # docs/HA.md "Connection status" (2026-10-18, additive; `[]` before anything reported,
    # absent on older apps).
    "connection_status": [
        {
            "key": f"twitch/eventsub/{CID}",
            "integration": "twitch",
            "component": "eventsub",
            "connection_id": CID,
            "subject": None,
            "label": None,
            "state": "connected",
            "since_ms": 1760800000000,
            "last_error": None,
            "last_error_ms": None,
            "drops": 0,
            "reconnects": 0,
            "crashes": 0,
            "queued": None,
            "counted": True,
        }
    ],
    "version": "2026.6.10",
    # docs/HA.md "Discord voice" (2026-10-21, additive; null with no live session, absent on
    # older apps). Names null without read_events_sensitive.
    "discord_voice": {
        "in_voice": True,
        "channel_id": "100000000000000001",
        "channel_name": "Stream lounge",
        "guild_name": "Kirbo's server",
        "call_kind": "server",
        "mute": False,
        "deaf": False,
        "input_mode": "voice_activity",
    },
    "update": {"version": "2026.7.1", "body": "notes", "ready": False},
}

# docs/HA.md "AFK numbers".
API_AFK: dict[str, Any] = {
    "afk": False,
    "idle_secs": 42,
    "threshold_secs": 180,
    "snooze_secs": None,
    "afk_in_secs": 138,
}


def test_api_state_maps_every_documented_field() -> None:
    """Every key the contract shows on `/api/state` must land somewhere we read."""
    data = _state_from_snapshot(API_STATE)

    inst = data.obs[CID]
    assert inst["label"] == "Home OBS"
    assert inst["connected"] is True
    assert inst["streaming"] is True
    assert inst["recording"] is False
    assert inst["current_scene"] == "Gaming"
    assert inst["stream_started_ms"] == 1700000000000
    assert inst["stream_delay_secs"] == 20
    assert inst["frozen"] is False
    assert inst["capture_stuck"] is True

    assert data.spotify == "playing"
    assert data.spotify_now is not None
    for key in ("title", "artist", "featuring", "album", "playlist", "playlist_url"):
        assert data.spotify_now[key] == API_STATE["spotify_now"][key]
    assert data.spotify_now["up_next_title"] == "Next"
    assert data.spotify_now["duration_ms"] == 180000
    # Position is deliberately dropped — it drifts every few seconds (see `_SPOTIFY_KEYS`).
    assert "position_ms" not in data.spotify_now
    # `enriching` / `direction` (2026-09-08) are transient track-change metadata, not now-playing
    # state: `enriching` flips back within a second and `direction` describes the last change.
    # Neither backs an attribute, so they must be tolerated, never mirrored.
    assert "enriching" not in data.spotify_now
    assert "direction" not in data.spotify_now

    tw = data.twitch["22222222-2222-2222-2222-222222222222"]
    assert tw["live"] is True
    assert tw["viewers"] == 42
    assert tw["chatters"] == 7
    assert tw["category_name"] == "Just Chatting"
    assert tw["box_art_url"] == "https://example.invalid/box.png"
    assert tw["started_at_ms"] == 1700000000000
    assert tw["followers"] == 1234
    assert tw["subs"] == 56

    # The README promises `data["variables"]`; nothing populated it until 2026-09-02.
    assert data.variables == {"deaths": "3", "mode": "gaming"}

    assert data.afk is False  # machine_state "active"
    assert data.input_overlay_visible is False
    assert data.input_overlay_auto_show_at_ms == 1700000300000
    assert data.now_playing_overlay_visible is False
    assert data.decision_waiting is True
    assert data.decision_needs == ["plugin_pair"]
    assert data.focused_app == "steam_app_599140"
    assert data.running_apps == ["steam_app_599140"]
    assert data.watched_focused is True
    assert data.watched_running is False
    assert data.watched_app_active is True
    assert data.version == "2026.6.10"
    assert data.update == {"version": "2026.7.1", "body": "notes", "ready": False}
    assert data.alerts == {
        ALERT_PRESET: {
            "name": "Main alerts",
            "queued": 3,
            "paused": False,
            "showing": "twitch_raid",
            "dropped": 0,
            "merged": 14,
        }
    }
    # `seq` (per-node ordering stamp) and `go_live_ok` (may THIS machine deliver a stream key to
    # that OBS) are consumer extras this integration has no use for — the contract only requires
    # that they are tolerated. `go_live_ok` is not surfaced: the HA box never sends a stream key.
    assert "go_live_ok" not in inst
    assert data.discord_voice == {
        "in_voice": True,
        "channel_id": "100000000000000001",
        "channel_name": "Stream lounge",
        "guild_name": "Kirbo's server",
        "call_kind": "server",
        "mute": False,
        "deaf": False,
        "input_mode": "voice_activity",
    }


def test_api_state_tolerates_the_obs_source_rows() -> None:
    """`obs_sources` (2026-09-26) is the deck tiles' per-source state. No entity reads it — a
    per-source entity would be created and removed at runtime as sources come and go — so it must
    only be tolerated, and must not disturb the OBS instance it describes."""
    assert "obs_sources" in API_STATE
    data = _state_from_snapshot(API_STATE)
    assert data.obs[CID]["current_scene"] == "Gaming"
    empty_rows = _state_from_snapshot({**API_STATE, "obs_sources": {}})
    assert set(data.obs[CID]) == set(empty_rows.obs[CID])
    # An older app omits the key entirely.
    older = {k: v for k, v in API_STATE.items() if k != "obs_sources"}
    assert _state_from_snapshot(older).obs == data.obs


def test_api_state_tolerates_an_app_without_decision_waiting() -> None:
    """An app older than 2026-11-08 sends no `decision_waiting`: nothing waiting, no error."""
    data = _state_from_snapshot({})
    assert data.decision_waiting is False
    assert data.decision_needs == []
    for junk in (None, "yes", 1, [], {"waiting": "yes", "needs": "deep_link"}):
        data = _state_from_snapshot({"decision_waiting": junk})
        assert data.decision_waiting is False, junk
        assert data.decision_needs == [], junk


def test_decision_waiting_frame_carries_the_documented_fields() -> None:
    frame = next(f for f in DOCUMENTED_EVENTS if f["type"] == "decision_waiting_changed")
    assert set(frame) == {"type", "waiting", "needs"}
    assert isinstance(frame["waiting"], bool)
    assert all(isinstance(n, str) for n in frame["needs"])


def test_api_state_tolerates_an_app_without_alert_presets() -> None:
    """`alerts` is additive (2026-10-15): an older app omits it, a current one with no preset
    sends `{}`. Both mean "no presets" — no entities, no error."""
    older = {k: v for k, v in API_STATE.items() if k != "alerts"}
    assert _state_from_snapshot(older).alerts == {}
    assert _state_from_snapshot({**API_STATE, "alerts": {}}).alerts == {}
    assert _state_from_snapshot({**API_STATE, "alerts": None}).alerts == {}


def test_alert_queue_frames_carry_every_documented_field() -> None:
    """The event carries the `/api/state` row's fields plus `preset_id`."""
    frames = [f for f in DOCUMENTED_EVENTS if f["type"] == "alert_queue_changed"]
    row_keys = set(next(iter(API_STATE["alerts"].values())))
    for frame in frames:
        assert set(frame) == row_keys | {"type", "preset_id"}
    assert any(f["name"] == "" for f in frames), "the deleted-preset frame is represented"


def test_api_state_seeds_the_connection_status_rows_by_key() -> None:
    """`connection_status` is additive (2026-10-18): an array on the wire, keyed here; an older app
    omits it (unknown, not "all fine")."""
    data = _state_from_snapshot(API_STATE)
    assert data.connection_status is not None
    row = data.connection_status[f"twitch/eventsub/{CID}"]
    assert row["state"] == "connected"
    assert row["connection_id"] == CID
    older = {k: v for k, v in API_STATE.items() if k != "connection_status"}
    assert _state_from_snapshot(older).connection_status is None
    assert _state_from_snapshot({**API_STATE, "connection_status": []}).connection_status == {}
    # `counted` (2026-10-19, additive): kept as sent; a row without it (an older app) counts.
    assert row["counted"] is True
    bare = {k: v for k, v in API_STATE["connection_status"][0].items() if k != "counted"}
    uncounted = {**bare, "key": "peer/link/vm", "counted": False}
    rows = _state_from_snapshot({**API_STATE, "connection_status": [bare, uncounted]})
    assert rows.connection_status is not None
    assert rows.connection_status[f"twitch/eventsub/{CID}"]["counted"] is True
    assert rows.connection_status["peer/link/vm"]["counted"] is False


def test_connection_status_frames_carry_the_rows_fields() -> None:
    """The changed event carries one whole `/api/state` row as `entry`."""
    row_keys = set(API_STATE["connection_status"][0])
    for frame in DOCUMENTED_EVENTS:
        if frame["type"] == "connection_status_changed":
            assert set(frame["entry"]) == row_keys
        if frame["type"] == "connection_status_removed":
            assert set(frame) == {"type", "key"}


def test_api_state_discord_voice_is_unknown_without_a_live_session() -> None:
    """`discord_voice` is `null` while the app has no live Discord session and absent on an app
    older than 2026-10-21 — both read as "unknown" (the entities go unavailable), never as
    "unmuted, not in voice"."""
    assert _state_from_snapshot({**API_STATE, "discord_voice": None}).discord_voice is None
    older = {k: v for k, v in API_STATE.items() if k != "discord_voice"}
    assert _state_from_snapshot(older).discord_voice is None
    assert _state_from_snapshot({**API_STATE, "discord_voice": "on"}).discord_voice is None


def test_api_state_discord_voice_tolerates_withheld_names_and_no_channel() -> None:
    """Without `read_events_sensitive` the names arrive null; out of voice every channel field is
    null. Neither may leave a stale name behind."""
    unscoped = {**API_STATE["discord_voice"], "channel_name": None, "guild_name": None}
    data = _state_from_snapshot({**API_STATE, "discord_voice": unscoped})
    assert data.discord_voice is not None
    assert data.discord_voice["in_voice"] is True
    assert data.discord_voice["channel_name"] is None
    assert data.discord_voice["guild_name"] is None
    idle = {
        **API_STATE["discord_voice"],
        "in_voice": False,
        "channel_id": None,
        "channel_name": None,
        "guild_name": None,
        "call_kind": None,
        "mute": True,
    }
    data = _state_from_snapshot({**API_STATE, "discord_voice": idle})
    assert data.discord_voice is not None
    assert data.discord_voice["in_voice"] is False
    assert data.discord_voice["call_kind"] is None
    assert data.discord_voice["mute"] is True


def test_discord_voice_frames_carry_the_documented_fields() -> None:
    """The channel event's names are nullable (both forms are in the fixture), and the settings
    event carries every current value plus its `previous_*`."""
    channel = [f for f in DOCUMENTED_EVENTS if f["type"] == "discord_voice_channel_changed"]
    keys = {
        "type",
        "channel_id",
        "channel_name",
        "guild_id",
        "guild_name",
        "call_kind",
        "previous_channel_id",
        "previous_channel_name",
    }
    assert all(set(f) == keys for f in channel)
    assert any(f["channel_name"] is None and f["channel_id"] for f in channel)
    assert any(isinstance(f["channel_name"], str) for f in channel)
    assert any(f["channel_id"] is None for f in channel), "a leave"
    settings = next(f for f in DOCUMENTED_EVENTS if f["type"] == "discord_voice_settings_changed")
    assert set(settings) == {
        "type",
        "mute",
        "deaf",
        "input_mode",
        "previous_mute",
        "previous_deaf",
        "previous_input_mode",
    }


def test_api_state_tolerates_an_empty_snapshot() -> None:
    """Nothing configured yet (or an older app) must not raise."""
    data = _state_from_snapshot({})
    assert data.obs == {}
    assert data.twitch == {}
    assert data.variables == {}
    assert data.spotify == "stopped"
    assert data.spotify_now is None
    assert data.afk is False
    assert data.alerts == {}
    assert data.discord_voice is None


def test_api_state_prefers_machine_state_over_the_afk_bool() -> None:
    data = _state_from_snapshot({**API_STATE, "machine_state": "afk", "afk": False})
    assert data.afk is True


def test_api_state_falls_back_to_the_afk_bool() -> None:
    """`machine_state` is a consumer extra; the mesh-shaped snapshot only has `afk`."""
    data = _state_from_snapshot({"afk": True})
    assert data.afk is True


def test_resync_preserves_the_live_only_scene_list() -> None:
    previous = _state_from_snapshot(API_STATE)
    previous.obs[CID]["scenes"] = ["Gaming", "BRB"]
    assert _state_from_snapshot(API_STATE, previous).obs[CID]["scenes"] == ["Gaming", "BRB"]


def test_afk_payload_maps_the_stable_numbers() -> None:
    data = SwitchboardData()
    assert _apply_afk(data, API_AFK) is True
    assert data.afk_threshold_secs == 180
    assert data.afk_snooze_until_ms is None
    # Resampling identical numbers is not a change (no needless entity rewrite).
    assert _apply_afk(data, API_AFK) is False


def test_afk_snooze_becomes_an_absolute_deadline() -> None:
    data = SwitchboardData()
    assert _apply_afk(data, {**API_AFK, "snooze_secs": 900}) is True
    assert data.afk_snooze_until_ms is not None
    # A second sample of the same window (a second later) must not re-fire.
    assert _apply_afk(data, {**API_AFK, "snooze_secs": 899}) is False
    # Cancelling it does.
    assert _apply_afk(data, {**API_AFK, "snooze_secs": None}) is True
    assert data.afk_snooze_until_ms is None


def test_afk_threshold_null_means_never() -> None:
    """A per-scene override of 0 ("never go AFK on this scene") reports `threshold_secs: null`."""
    data = SwitchboardData()
    _apply_afk(data, API_AFK)
    assert _apply_afk(data, {**API_AFK, "threshold_secs": None}) is True
    assert data.afk_threshold_secs is None


@pytest.mark.parametrize("frame", DOCUMENTED_EVENTS, ids=lambda f: f["type"])
def test_every_documented_event_is_json_shaped(frame: dict[str, Any]) -> None:
    """Cheap sanity net so a malformed fixture can't make the coordinator tests vacuous."""
    assert isinstance(frame.get("type"), str)


# docs/HA.md "Connections & current state" — one `GET /api/connections` row, verbatim.
API_CONNECTION: dict[str, Any] = {
    "id": CID,
    "integration": "obs",
    "label": "Home OBS",
    "is_default": True,
    "enabled": True,
    "needs_reauth": False,
    "alert_on_launch": False,
    "created_at": 1700000000,
}


def test_connections_row_carries_needs_reauth() -> None:
    """`needs_reauth` (Twitch AND Home Assistant connections, written the moment the provider
    rejects the credential) is what the "needs re-authentication" sensor reads. A row from an
    older app omits it entirely, which must read as "fine", not as a problem."""
    assert API_CONNECTION["needs_reauth"] is False
    assert {"id", "integration", "label", "is_default", "enabled"} <= set(API_CONNECTION)


def test_redacted_frames_keep_their_shape() -> None:
    """docs/HA.md "Two read scopes": a consumer without `read_events_sensitive` receives
    `rule_fired` / `overlay_alert` with `value` / `text` as an EMPTY STRING — same type, same
    keys, nothing absent. Anything reading them must treat "" as "not disclosed" rather than
    KeyError on a missing field or render a blank as a real value.
    """
    redacted = [f for f in DOCUMENTED_EVENTS if f["type"] in ("rule_fired", "overlay_alert")]
    assert {f["type"] for f in redacted} == {"rule_fired", "overlay_alert"}
    for frame in redacted:
        field = "value" if frame["type"] == "rule_fired" else "text"
        assert field in frame, "the redacted field is emptied, never dropped"
        assert isinstance(frame[field], str)
    # Both the emptied and the populated form are represented, so a consumer is exercised against
    # each one.
    assert any(f["value"] == "" for f in redacted if f["type"] == "rule_fired")
    assert any(f["value"] for f in redacted if f["type"] == "rule_fired")
    assert any(f["text"] == "" for f in redacted if f["type"] == "overlay_alert")
    assert any(f["text"] for f in redacted if f["type"] == "overlay_alert")


def test_chat_message_is_redacted_not_withheld() -> None:
    """docs/HA.md `twitch_chat_message`: the frame ALWAYS arrives, and `author` / `text` are
    `null` (not "" and not absent) unless both the app's `full` detail setting and the
    `read_events_sensitive` scope hold. Both forms must be in the fixture so a `str` assumption
    anywhere in the consumer is caught (SB-E-034)."""
    chat = [f for f in DOCUMENTED_EVENTS if f["type"] == "twitch_chat_message"]
    assert len(chat) == 2
    for frame in chat:
        assert {"connection_id", "channel", "author", "text", "action", "first"} <= set(frame)
    assert any(f["author"] is None and f["text"] is None for f in chat)
    assert any(isinstance(f["author"], str) and isinstance(f["text"], str) for f in chat)


def test_peer_obs_rows_carry_go_live_ok() -> None:
    """`go_live_ok` (2026-09-02) sits on every `obs` row — `/api/state` AND `peer_state_changed`."""
    peer = next(f for f in DOCUMENTED_EVENTS if f["type"] == "peer_state_changed")
    assert all("go_live_ok" in row for row in peer["obs"])
    assert all("go_live_ok" in row for row in API_STATE["obs"])
