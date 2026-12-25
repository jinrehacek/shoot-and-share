"""Keyboard and drag behavior of shoot-select, driven without a display."""
import importlib.machinery
import importlib.util
import os
import types
import unittest
from pathlib import Path
from unittest import mock

from selection import Output, Rect


def load():
    path = Path(__file__).resolve().with_name('shoot-select')
    loader = importlib.machinery.SourceFileLoader('shoot_select', str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader('shoot_select', loader))
    # The script re-executes itself unless the layer shell is preloaded.
    with mock.patch.dict(os.environ, LD_PRELOAD='libgtk4-layer-shell.so.0'):
        loader.exec_module(module)
    return module


app = load()
Gdk = app.Gdk
SCREEN, OTHER = Rect(0, 0, 1920, 1200), Rect(1920, 0, 1536, 960)
OUTPUTS = [Output('eDP-1', SCREEN, 1920, 1200), Output('HDMI-A-1', OTHER, 1920, 1200)]
REGION = Rect(500, 300, 400, 200)


class Input(unittest.TestCase):
    def start(self, initial, region=None):
        self.session = app.Session(OUTPUTS, {}, initial, region)
        self.canvas = types.SimpleNamespace(session=self.session)
        self.canvas.on_control = lambda held: app.Canvas.on_control(self.canvas, held)
        self.canvas.on_shift = lambda held: app.Canvas.on_shift(self.canvas, held)

    def press(self, key, control=False):
        app.Canvas.on_key(self.canvas, None, key, key, Gdk.ModifierType.CONTROL_MASK if control else 0)

    def release(self, key):
        app.Canvas.on_key_released(self.canvas, None, key, key, 0)

    def ctrl_a(self):
        self.press(Gdk.KEY_a, control=True)
        self.release(Gdk.KEY_a)
        return self.session.selection

    def drag(self, x, y, dx, dy):
        self.session.begin_drag(x, y)
        self.session.update_drag(dx, dy, False)
        self.session.end_drag()
        return self.session.selection


class WholeScreen(Input):
    def test_ctrl_a_toggles_between_the_screen_and_the_selection(self):
        self.start(REGION)
        self.assertEqual([self.ctrl_a() for _ in range(3)], [SCREEN, REGION, SCREEN])

    def test_a_full_screen_start_shrinks_to_the_last_region(self):
        self.start(SCREEN, REGION)
        self.assertEqual([self.ctrl_a() for _ in range(3)], [REGION, SCREEN, REGION])

    def test_a_full_screen_start_without_a_region_clears(self):
        self.start(SCREEN)
        self.assertEqual([self.ctrl_a() for _ in range(2)], [None, SCREEN])

    def test_a_region_that_became_the_whole_screen_is_not_a_way_back(self):
        self.start(SCREEN, SCREEN)
        self.assertIsNone(self.ctrl_a())

    def test_the_toolbar_button_does_the_same(self):
        self.start(SCREEN, REGION)
        self.session.activate(('screen',))
        self.assertEqual(self.session.selection, REGION)

    def test_holding_ctrl_a_toggles_once(self):
        self.start(REGION)
        for _ in range(4):
            self.press(Gdk.KEY_a, control=True)
        self.assertEqual(self.session.selection, SCREEN)
        self.release(Gdk.KEY_a)
        self.assertEqual(self.ctrl_a(), REGION)

    def test_ctrl_a_uses_the_monitor_under_the_pointer(self):
        self.start(REGION)
        self.session.pointer_output = OUTPUTS[1]
        self.assertEqual(self.ctrl_a(), OTHER)

    def test_the_region_to_remember_is_the_last_one_smaller_than_a_screen(self):
        self.start(REGION)
        self.assertEqual(self.session.last_region(), REGION)
        self.ctrl_a()
        self.assertEqual(self.session.last_region(), REGION)
        self.start(SCREEN)
        self.assertIsNone(self.session.last_region())


class Dragging(Input):
    def test_a_drag_inside_a_full_screen_draws_a_new_selection(self):
        self.start(SCREEN)
        self.assertEqual(self.drag(800, 500, 100, 50), Rect(800, 500, 100, 50))

    def test_a_shaky_click_keeps_the_full_screen(self):
        self.start(SCREEN)
        self.assertEqual(self.drag(800, 500, 6, 5), SCREEN)

    def test_a_drag_inside_a_region_moves_it(self):
        self.start(REGION)
        self.assertEqual(self.drag(700, 400, 10, 20), Rect(510, 320, 400, 200))

    def test_ctrl_mid_resize_does_not_jump(self):
        self.start(REGION)
        self.session.begin_drag(900, 400)
        self.session.update_drag(100, 0, False)
        self.press(Gdk.KEY_Control_L)
        self.assertEqual(self.session.selection, Rect(500, 300, 500, 200))
        self.session.update_drag(110, 0, True)
        self.release(Gdk.KEY_Control_L)
        self.assertEqual(self.session.selection, Rect(490, 300, 520, 200))

    def test_keys_leave_the_selection_alone_during_a_drag(self):
        self.start(REGION)
        self.session.begin_drag(900, 400)
        self.press(Gdk.KEY_a, control=True)
        self.press(Gdk.KEY_Left)
        self.assertEqual(self.session.selection, REGION)


if __name__ == '__main__':
    unittest.main()
