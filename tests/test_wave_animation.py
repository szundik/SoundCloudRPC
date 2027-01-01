"""Fullscreen animation must stop cleanly when playback or motion stops."""

import unittest
from unittest.mock import patch

from lyrics import FullscreenLyricsView


class Flag:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class Canvas:
    def __init__(self):
        self.coordinates = {}

    def coords(self, item, *values):
        self.coordinates[item] = values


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
        self.assertEqual(view.window.delay, 80)
        self.assertNotEqual(view.canvas.coordinates[1], (10, 80, 13, 120))
        view.playing = False
        view._wave_tick()
        self.assertEqual(view.canvas.coordinates[1], (10, 80, 13, 120))
        self.assertEqual(view.window.delay, 250)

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
