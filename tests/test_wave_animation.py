"""Fullscreen animation must stop cleanly when playback or motion stops."""

import unittest
from unittest.mock import MagicMock, patch

from lyrics import FullscreenLyricsView


class Flag:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class Canvas:
    def __init__(self):
        self.coordinates = {}
        self.options = {}

    def coords(self, item, *values):
        self.coordinates[item] = values

    def itemconfigure(self, item, **options):
        self.options.setdefault(item, {}).update(options)


class Window:
    def after(self, delay, callback):
        self.delay = delay
        return "timer"


class MotionTests(unittest.TestCase):
    def test_motion_stops_and_restores_bars_on_pause_or_toggle(self):
        view = FullscreenLyricsView.__new__(FullscreenLyricsView)
        view.owner = type("Owner", (), {"animations_enabled": Flag(True),
                                       "wave_animation": Flag(True)})()
        view.tk = type("Tk", (), {"TclError": RuntimeError})
        view.canvas = Canvas()
        view.window = Window()
        view.wave_geometry = (10, 100, 40, 6, 3)
        view.waveform = [1.0, 0.5]
        view.wave_items = [1, 2]
        view.audio_levels = None
        view.wave_envelope = [0.0] * 12
        view.playing = True
        view.wave_was_moving = False
        with patch("lyrics.time.monotonic", return_value=0):
            view._wave_tick()
        self.assertEqual(view.window.delay, 33)
        self.assertNotEqual(view.canvas.coordinates[1], (10, 80, 13, 120))
        view.playing = False
        view._wave_tick()
        self.assertEqual(view.canvas.coordinates[1], (10, 80, 13, 120))
        self.assertEqual(view.window.delay, 250)

    def test_timeline_updates_existing_bars_and_labels(self):
        view = FullscreenLyricsView.__new__(FullscreenLyricsView)
        view.canvas = Canvas()
        view.wave_items = [1, 2, 3, 4]
        view.wave_active_bars = None
        view.colors = {"accent": "orange"}
        view.progress = 0.5
        view.position = 5
        view.remaining = 25
        view._update_wave_progress()
        self.assertEqual(view.canvas.options[2]["fill"], "orange")
        self.assertEqual(view.canvas.options[3]["fill"], "#c6c6ca")
        self.assertEqual(view.canvas.options["wave_elapsed"]["text"], "00:05")
        self.assertEqual(view.canvas.options["wave_remaining"]["text"], "−00:25")
        self.assertEqual(view.wave_items, [1, 2, 3, 4])

    def test_progress_tick_does_not_rebuild_fullscreen(self):
        view = FullscreenLyricsView.__new__(FullscreenLyricsView)
        view.owner = type("Owner", (), {"animations_enabled": Flag(True)})()
        view.title, view.artist, view.artwork_key = "Song", "Artist", None
        view.lyrics = []
        view.lyric_focus = 0
        view.render_key = ("Song", "Artist", None, True, (), (("accent", "orange"),))
        view._draw = MagicMock()
        view._update_wave_progress = MagicMock()
        view._start_lyric_motion = MagicMock()
        view.update_track("Song", "Artist", None, 12, 100, 88, 0.12,
                          True, {"accent": "orange"}, [], 0)
        view._draw.assert_not_called()
        view._update_wave_progress.assert_called_once()

    def test_audio_levels_control_wave_height(self):
        view = FullscreenLyricsView.__new__(FullscreenLyricsView)
        view.owner = type("Owner", (), {"animations_enabled": Flag(True),
                                       "wave_animation": Flag(True)})()
        view.tk = type("Tk", (), {"TclError": RuntimeError})
        view.canvas = Canvas()
        view.window = Window()
        view.wave_geometry = (10, 100, 40, 6, 3)
        view.waveform = [1.0, 1.0]
        view.wave_items = [1, 2]
        view.audio_levels = [1.0, 0.0] + [0.0] * 10
        view.wave_envelope = [0.0] * 12
        view.playing = True
        view.wave_was_moving = False
        view._wave_tick()
        a = view.canvas.coordinates[1]
        b = view.canvas.coordinates[2]
        self.assertGreater(a[3] - a[1], b[3] - b[1])
        view.playing = True
        view.owner.wave_animation.value = False
        view._wave_tick()
        self.assertEqual(view.canvas.coordinates[1], (10, 80, 13, 120))


if __name__ == "__main__":
    unittest.main()
