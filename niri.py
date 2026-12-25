"""What Niri knows about the screen: output names, and where the windows are.

Niri reports the exact position of floating windows only. For tiled ones it
gives sizes and the column order, not how far the workspace is scrolled or how
much a bar takes. Those two offsets are found by looking for the window borders
in the frozen capture. When they do not show clearly, the windows are left out
rather than guessed.
"""
import json
import os
import re
import socket
from pathlib import Path

from selection import Rect

DEFAULT_GAPS = 16  # Niri's own default.
DIFFERENT = 6  # Two neighboring pixels this far apart in any channel show an edge.
CLEAR = .5  # Share of an edge's length that must look like a window border.
MARGIN = .1  # How much better than any other position the best one must be.
LIKELY = .15  # Head start for offsets Niri's own layout rules produce.
MIN_VISIBLE = 8  # Logical pixels of a window that must be on screen to offer it.


def ask(request):
    """Niri's answer to an IPC request, or None without Niri."""
    path = os.environ.get('NIRI_SOCKET')
    if not path:
        return None
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(.5)
            connection.connect(path)
            connection.sendall(json.dumps(request).encode() + b'\n')
            with connection.makefile('rb') as reply:
                return json.loads(reply.readline())['Ok'][request]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def output_names():
    return [name for name, output in (ask('Outputs') or {}).items() if output.get('logical')]


def configured_gaps():
    path = os.environ.get('NIRI_CONFIG') or (
        Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'niri/config.kdl')
    try:
        found = re.findall(r'^\s*gaps\s+(\d+(?:\.\d+)?)', Path(path).read_text(), re.MULTILINE)
    except (OSError, UnicodeDecodeError):
        found = []
    return sorted({float(value) for value in found}) or [DEFAULT_GAPS]


def window_layout():
    """Everything find_windows needs, asked for at the moment of the capture."""
    windows, workspaces = ask('Windows'), ask('Workspaces')
    if not windows or not workspaces or (ask('OverviewState') or {}).get('is_open'):
        return None
    return {'windows': windows, 'workspaces': workspaces, 'gaps': configured_gaps()}


def find_windows(layout, outputs, images):
    """Visible windows as global rectangles, frontmost first.

    images maps output names to (height, width, 3) byte arrays.
    """
    found = []
    for output in outputs:
        workspace = next((w for w in layout['workspaces'] if w['output'] == output.name and w['is_active']), None)
        if not workspace:
            continue
        windows = [w for w in layout['windows'] if w['workspace_id'] == workspace['id'] and w.get('layout')]
        floating = [w for w in windows if w['layout']['tile_pos_in_workspace_view']]
        # Niri does not report the stacking order; the last focused one is on top.
        floating.sort(key=last_focus, reverse=True)
        scale = output.scale
        # Everything below is in the output's own pixels: Niri aligns windows to those.
        tiles = [(tuple(value * scale for value in w['layout']['tile_pos_in_workspace_view']), w['layout'])
                 for w in floating]
        covered = [Rect(x, y, *(value * scale for value in tile['tile_size'])) for (x, y), tile in tiles]
        columns = {}
        for window in windows:
            if window['layout']['pos_in_scrolling_layout']:
                column, row = window['layout']['pos_in_scrolling_layout']
                columns.setdefault(column, []).append((row, window))
        columns = [[w for _, w in sorted(columns[key], key=lambda item: item[0])] for key in sorted(columns)]
        if columns:
            tiles += locate_tiled(columns, workspace.get('active_window_id'), output, images[output.name],
                                  layout['gaps'], covered)
        for (x, y), tile in tiles:
            left, top = (round(at + offset * scale) for at, offset in zip((x, y), tile['window_offset_in_tile']))
            right, bottom = left + round(tile['window_size'][0] * scale), top + round(tile['window_size'][1] * scale)
            left, top = max(left, 0), max(top, 0)
            right, bottom = min(right, output.pixel_w), min(bottom, output.pixel_h)
            if min(right - left, bottom - top) < MIN_VISIBLE:
                continue
            rect = Rect(output.rect.x + logical(left, scale), output.rect.y + logical(top, scale),
                        logical(right - left, scale), logical(bottom - top, scale))
            if rect not in found:
                found.append(rect)
    return found


def last_focus(window):
    stamp = window.get('focus_timestamp') or {}
    return stamp.get('secs', 0), stamp.get('nanos', 0)


def logical(pixels, scale):
    value = pixels / scale
    return int(value) if value == int(value) else value


def locate_tiled(columns, active_id, output, image, gap_values, covered):
    """[((x, y), layout)] for the tiled windows of one workspace, or [] when unsure."""
    active = next((index for index, column in enumerate(columns)
                   if any(window['id'] == active_id for window in column)), None)
    if active is None:  # A floating window has the focus: the last focused tile tells.
        active = max(range(len(columns)), key=lambda index: max(map(last_focus, columns[index])))
    scale, width, height = output.scale, output.pixel_w, output.pixel_h
    sizes = [[tuple(value * scale for value in window['layout']['tile_size']) for window in column]
             for column in columns]
    widths = [max(w for w, _ in column) for column in sizes]
    # A full-screen column ignores bars and gaps; next to one, others are off screen or beside it.
    full = [any(w >= width - .5 and h >= height - .5 for w, h in column) for column in sizes]
    border = round(columns[active][0]['layout']['window_offset_in_tile'][0] * scale)
    if full[active] and not border:
        return [((0, 0), max(columns[active], key=last_focus)['layout'])]
    edges = best = None
    for gap in (value * scale for value in gap_values):
        starts, x = [], 0
        for column_width in widths:
            starts.append(x)
            x += column_width + gap
        stacks = []  # Per column: [(space above the tile, its height, layout)].
        for column, column_sizes in zip(columns, sizes):
            total = sum(h for _, h in column_sizes) + gap * (len(column) + 1)
            if total > height + 1:  # Tabs: only the last focused window shows.
                front = max(range(len(column)), key=lambda index: last_focus(column[index]))
                stacks.append([(0, column_sizes[front][1], column[front]['layout'])])
                continue
            stack, y = [], 0
            for window, (_, h) in zip(column, column_sizes):
                stack.append((y, h, window['layout']))
                y += h + gap
            stacks.append(stack)
        # A tab's hidden windows still tell how tall a column can be.
        bottoms = [max(max(top + h for top, h, _ in stack), max(h for _, h in column_sizes))
                   for stack, column_sizes, is_full in zip(stacks, sizes, full) if not is_full or border]
        spare = round(height - max(bottoms) - 2 * gap)
        if spare < 0:
            continue
        shown = min(max(top + h for top, h, _ in stack) for stack in stacks)
        edges = edges or (Edges(image, covered),
                          Edges(image.transpose(1, 0, 2), [Rect(r.y, r.x, r.h, r.w) for r in covered]))
        view = find_view(starts, widths, active, width, gap, border, edges[0], (spare + gap, gap + shown))
        bar = view and find_bar(starts, widths, stacks, view[1], width, height, gap, spare, border, edges[1])
        if bar and (best is None or view[0] + bar[0] > best[0]):
            best = view[0] + bar[0], [((start - view[1], bar[1] + gap + top), tile)
                                      for start, stack in zip(starts, stacks) for top, _, tile in stack]
    return best[1] if best else []


def find_view(starts, widths, active, width, gap, border, edges, rows):
    """(score, how far the workspace is scrolled), or None when unsure."""
    likely = set()
    for start, column_width in zip(starts, widths):
        padding = min(max((width - column_width) / 2, 0), gap)
        likely.update((round(start - padding), round(start + column_width + padding - width),
                       round(start - (width - column_width) / 2)))
    # The active column is as far on screen as it fits.
    low, high = sorted((round(starts[active]), round(starts[active] + widths[active] - width)))
    # Without borders the edges alone are weak evidence, so only positions Niri would choose count.
    positions = range(low, high + 1) if border else [view for view in likely if low <= view <= high]

    def score(view):
        lines = edge_lines([(start - view, start - view + w) for start, w in zip(starts, widths)], width)
        return edges.score([(kind, at, rows) for kind, at in lines], border), lines
    return clearest(positions, likely, score)


def find_bar(starts, widths, stacks, view, width, height, gap, spare, border, edges):
    """(score, space above the columns), or None when unsure."""
    def score(bar):
        lines = []
        for start, column_width, stack in zip(starts, widths, stacks):
            span = max(start - view, 0), min(start - view + column_width, width)
            if span[1] - span[0] >= MIN_VISIBLE:
                tiles = [(bar + gap + top, bar + gap + top + h) for top, h, _ in stack]
                lines += [(kind, at, span) for kind, at in edge_lines(tiles, height)]
        return edges.score(lines, border), [(kind, at) for kind, at, _ in lines]
    return clearest(range(spare + 1), {0, spare}, score)


def edge_lines(spans, limit):
    """The visible borders of neighboring spans: ('start' | 'end' | 'both', position)."""
    lines = []
    for index, (start, end) in enumerate(spans):
        touches_previous = index and abs(spans[index - 1][1] - start) < .5
        touches_next = index + 1 < len(spans) and abs(spans[index + 1][0] - end) < .5
        if 0 < start < limit:
            lines.append(('both' if touches_previous else 'start', start))
        if 0 < end < limit and not touches_next:
            lines.append(('end', end))
    return lines


def clearest(positions, likely, score):
    """(score, position) when one position clearly fits best, or None.

    score(position) gives the matching share and the border lines it expects.
    """
    ranked = []
    for position in positions:
        value, lines = score(position)
        if value is None:  # No border on screen to check: only a position Niri would choose.
            value = CLEAR if position in likely else 0
        lines = {(kind, round(at)) for kind, at in lines}
        ranked.append((value + (LIKELY if position in likely else 0), value, position, lines))
    if not ranked:
        return None
    top = max(item[0] for item in ranked)
    close = [item for item in ranked if item[0] > top - MARGIN and item[1] >= CLEAR]
    if not close:
        return None
    # An explanation that also accounts for more borders beats one that leaves them unexplained.
    _, value, position, lines = max(close, key=lambda item: (len(item[3]), item[0]))
    places = {at for _, at in lines}
    for _, _, other, other_lines in close:
        if other != position and not (lines == other_lines and lines or {at for _, at in other_lines} < places):
            return None
    return value, position


class Edges:
    """Finds upright window borders in an image; transpose it for level ones."""

    def __init__(self, image, covered):
        import numpy as np
        pixels = image.astype(np.int16)
        height, width = pixels.shape[:2]
        # across[y, x]: pixel x differs from the one to its left; along: from the one above.
        self.across = np.ones((height, width + 1), bool)
        self.across[:, 1:width] = (np.abs(np.diff(pixels, axis=1)) > DIFFERENT).any(axis=2)
        self.along = np.zeros((height, width), bool)
        self.along[1:] = (np.abs(np.diff(pixels, axis=0)) > DIFFERENT).any(axis=2)
        self.open = np.ones((height, width), bool)  # Not under a floating window.
        for rect in covered:
            x0, y0, x1, y1 = (max(0, round(value)) for value in (rect.x, rect.y, rect.right, rect.bottom))
            self.open[y0:y1, x0:x1] = False

    def strip(self, first, last, rows, seam=None):
        """Whether each row has one even color from first to last, and another on both sides."""
        if first < 0 or last > self.along.shape[1]:
            return None
        across = self.across[rows]
        result = across[:, first] & across[:, last] & ~self.along[rows, first]
        for x in range(first + 1, last):
            if x != seam:  # Two touching borders may have different colors.
                result &= ~across[:, x]
        return result

    def matches(self, kind, at, rows, border):
        """Whether each row looks like this kind of border at pixel column at."""
        if not border:  # Only a sharp change with calm surroundings can tell.
            across = self.across[rows]
            return across[:, at] & ~across[:, at - 1] & ~across[:, at + 1]
        if kind == 'both':
            return self.strip(at - border, at + border, rows, seam=at)
        inside, outside = (at, at - border) if kind == 'start' else (at - border, at)
        result = self.strip(inside, inside + border, rows)
        neighbor = self.strip(outside, outside + border, rows)
        # A second border right outside means another window touches this one.
        return result if result is None or neighbor is None else result & ~neighbor

    def score(self, lines, border):
        """Share of the lines' length that looks like window borders, or None without lines."""
        good = total = 0
        for kind, at, (start, end) in lines:
            at, rows = round(at), slice(round(start), round(end))
            if not 0 < at < self.along.shape[1] - 1:
                continue
            visible = self.open[rows, at]
            total += int(visible.sum())
            matches = self.matches(kind, at, rows, border)
            if matches is not None:
                good += int((matches & visible).sum())
        return good / total if total else None
