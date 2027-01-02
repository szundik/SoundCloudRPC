"""The bridge picks up tray preferences while no track is playing."""

import unittest
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import main
from models import Song


class TrayPreferenceIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_notification_preference_applies_to_next_track_without_restart(self):
        tracks = [Song("First", "Artist", "SoundCloud", True),
                  Song("Second", "Artist", "SoundCloud", True), None]
        settings = [{"tray_always_visible": False, "notifications": False},
                    {"tray_always_visible": False, "notifications": True},
                    {"tray_always_visible": False, "notifications": True}]
        class FakeTray:
            def __init__(self, _on_click, on_exit):
                self.on_exit = on_exit
                self.count = 0
            def update(self, _song, always_visible=False):
                self.count += 1
                if self.count == 3:
                    self.on_exit()

        discord = MagicMock()
        discord.connect = AsyncMock()
        discord.clear = AsyncMock()
        discord.update = AsyncMock(return_value=True)
        original_sleep = asyncio.sleep
        async def yield_now(_seconds):
            await original_sleep(0)
        with patch.object(main, "start_bridge_server"), \
             patch.object(main, "get_current_song", new=AsyncMock(side_effect=tracks)), \
             patch.object(main, "load_settings", side_effect=settings), \
             patch.object(main, "load_lyrics_cache", return_value=(True, None)), \
             patch.object(main, "SoundCloudTray", FakeTray), \
             patch.object(main, "discord_rpc", discord), \
             patch.object(main, "send_notification", new=AsyncMock()) as send, \
             patch.object(main.asyncio, "sleep", side_effect=yield_now):
            await main.main()
        send.assert_awaited_once_with(tracks[1])

    async def test_duplicate_bridge_exits_without_competing_for_discord(self):
        with patch.object(main, "start_bridge_server", side_effect=main.BridgeStartError()), \
             patch.object(main, "probe_bridge", return_value="bridge"), \
             patch.object(main, "report_bridge_start_error") as report, \
             patch.object(main, "SoundCloudTray") as tray, \
             patch.object(main, "discord_rpc") as discord:
            await main.main()
        report.assert_not_called()
        tray.assert_not_called()
        discord.connect.assert_not_called()

    async def test_unrelated_port_conflict_is_reported(self):
        with patch.object(main, "start_bridge_server", side_effect=main.BridgeStartError()), \
             patch.object(main, "probe_bridge", return_value="other"), \
             patch.object(main, "report_bridge_start_error") as report, \
             patch.object(main, "SoundCloudTray") as tray:
            await main.main()
        report.assert_called_once()
        tray.assert_not_called()

    async def test_idle_preference_changes_apply_without_restart(self):
        updates = []

        class FakeTray:
            def __init__(self, _on_click, on_exit):
                self.on_exit = on_exit

            def update(self, song, always_visible=False):
                updates.append((song, always_visible))
                if len(updates) == 2:
                    self.on_exit()

        discord = MagicMock()
        discord.connect = AsyncMock()
        discord.clear = AsyncMock()
        settings = [{"tray_always_visible": False}, {"tray_always_visible": True}]
        with patch.object(main, "start_bridge_server") as start, \
             patch.object(main, "get_current_song", new=AsyncMock(return_value=None)), \
             patch.object(main, "load_settings", side_effect=settings), \
             patch.object(main, "SoundCloudTray", FakeTray), \
             patch.object(main, "discord_rpc", discord), \
             patch.object(main.asyncio, "sleep", new=AsyncMock()):
            await main.main()
        self.assertEqual(updates, [(None, False), (None, True)])
        discord.clear.assert_awaited_once()
        start.return_value.shutdown.assert_called_once()
        start.return_value.server_close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
