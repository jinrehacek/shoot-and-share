"""Finding windows in synthetic captures drawn the way Niri lays windows out."""
import unittest

import numpy as np

import niri
from selection import Output, Rect

ACTIVE, INACTIVE = (138, 173, 244), (54, 58, 79)


class Desk:
    """One output with bordered columns of windows; draws the capture and the matching IPC answers."""

    def __init__(self, width=800, height=500, bar=20, gap=0, border=2):
        self.width, self.height, self.bar, self.gap, self.border = width, height, bar, gap, border
        noise = np.random.default_rng(1).integers(0, 255, (height, width, 3))
        self.image = noise.astype(np.uint8)
        self.image[:bar] = (24, 25, 38)
        self.windows, self.truth = [], []

    def add(self, x, y, w, h, column=None, row=1, active=False, floating=False):
        number, b = len(self.windows) + 1, self.border
        x0, x1, y0, y1 = max(x, 0), min(x + w, self.width), max(y, 0), min(y + h, self.height)
        if x1 > x0:
            self.image[y0:y1, x0:x1] = ACTIVE if active else INACTIVE
            inside = slice(max(y + b, 0), y + h - b), slice(max(x + b, 0), max(min(x + w - b, self.width), 0))
            self.image[inside] = (240, 240, 240)
            self.image[inside][:, ::7] = 90  # Content with upright lines of its own.
            left, right = max(x + b, 0), min(x + w - b, self.width)
            if right - left >= 8:
                self.truth.append(Rect(left, y + b, right - left, h - 2 * b))
        self.windows.append({
            'id': number, 'workspace_id': 1, 'focus_timestamp': {'secs': 99 if active else number, 'nanos': 0},
            'layout': {'pos_in_scrolling_layout': None if floating else [column, row], 'tile_size': [w, h],
                       'window_size': [w - 2 * b, h - 2 * b], 'window_offset_in_tile': [b, b],
                       'tile_pos_in_workspace_view': [x, y] if floating else None}})
        if active:
            self.active = number

    def find(self):
        layout = {'windows': self.windows, 'gaps': [self.gap], 'workspaces': [
            {'id': 1, 'output': 'A', 'is_active': True, 'active_window_id': self.active},
            {'id': 2, 'output': 'A', 'is_active': False, 'active_window_id': None}]}
        output = Output('A', Rect(0, 0, self.width, self.height), self.width, self.height)
        return niri.find_windows(layout, [output], {'A': self.image})


class FindWindows(unittest.TestCase):
    def check(self, desk):
        self.assertCountEqual(desk.find(), desk.truth)

    def test_two_columns_under_a_bar(self):
        desk = Desk()
        desk.add(0, 20, 400, 480, 1)
        desk.add(400, 20, 400, 480, 2, active=True)
        self.check(desk)

    def test_columns_scrolled_partly_off_screen(self):
        for scrolled in (100, 137):  # Right-aligned as Niri would, and somewhere in between.
            with self.subTest(scrolled=scrolled):
                desk = Desk()
                desk.add(-scrolled, 20, 400, 480, 1)
                desk.add(400 - scrolled, 20, 500, 480, 2, active=True)
                self.check(desk)

    def test_a_stack_with_gaps_and_no_bar(self):
        desk = Desk(bar=0, gap=10)
        desk.add(10, 10, 385, 200, 1)
        desk.add(10, 220, 385, 270, 1, row=2)
        desk.add(405, 10, 385, 480, 2, active=True)
        self.check(desk)

    def test_floating_windows_come_first(self):
        desk = Desk()
        desk.add(0, 20, 400, 480, 1)
        desk.add(400, 20, 400, 480, 2, active=True)
        desk.add(300, 100, 200, 150, floating=True)
        self.assertEqual(desk.find()[0], Rect(302, 102, 196, 146))
        self.check(desk)

    def test_unclear_borders_are_not_guessed(self):
        desk = Desk()
        desk.add(0, 20, 400, 480, 1)
        desk.add(400, 20, 400, 480, 2, active=True)
        desk.image[:] = np.random.default_rng(2).integers(0, 255, desk.image.shape)
        self.assertEqual(desk.find(), [])

    def test_wrong_gaps_never_give_a_wrong_place(self):
        desk = Desk(gap=10)
        desk.add(10, 30, 385, 460, 1)
        desk.add(405, 30, 385, 460, 2, active=True)
        for desk.gap in (0, 4, 16):
            self.assertLessEqual(set(desk.find()), set(desk.truth))


if __name__ == '__main__':
    unittest.main()
