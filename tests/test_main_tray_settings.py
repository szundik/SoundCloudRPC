"""The bridge picks up tray preferences while no track is playing."""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import main


class TrayPreferenceIntegrationTests(unittest.IsolatedAsyncioTestCase):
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
        with patch.object(main, "start_bridge_server"), \
             patch.object(main, "get_current_song", new=AsyncMock(return_value=None)), \
             patch.object(main, "load_settings", side_effect=settings), \
             patch.object(main, "SoundCloudTray", FakeTray), \
             patch.object(main, "discord_rpc", discord), \
             patch.object(main.asyncio, "sleep", new=AsyncMock()):
            await main.main()
        self.assertEqual(updates, [(None, False), (None, True)])
        discord.clear.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
