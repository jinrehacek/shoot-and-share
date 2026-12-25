"""Turn a selection, the frozen captures, and annotations into PNG bytes."""
import io

import cairo
import gi
import numpy as np

gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf  # noqa: E402

from selection import Arrow, Box, Outline, Pixelate, Rect, Stroke, cover_pixels, crop_plan  # noqa: E402


def crop(selection, outputs, pixbufs):
    width, height, pieces = crop_plan(selection, outputs)
    if len(pieces) == 1 and (pieces[0][1][2:] == pieces[0][2][2:]):
        name, (sx, sy, w, h), _ = pieces[0]
        return pixbufs[name].new_subpixbuf(sx, sy, w, h).copy()
    # Areas outside every monitor stay transparent.
    result = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, width, height)
    result.fill(0)
    for name, (sx, sy, sw, sh), (dx, dy, dw, dh) in pieces:
        scale_x, scale_y = dw / sw, dh / sh
        same = scale_x == 1 and scale_y == 1
        pixbufs[name].scale(result, dx, dy, dw, dh, dx - sx * scale_x, dy - sy * scale_y,
                            scale_x, scale_y,
                            GdkPixbuf.InterpType.NEAREST if same else GdkPixbuf.InterpType.BILINEAR)
    return result


def pixel_array(pixbuf):
    """The pixbuf's pixels as a read-only (height, width, channels) array."""
    width, height, channels = pixbuf.get_width(), pixbuf.get_height(), pixbuf.get_n_channels()
    data, stride = pixbuf.read_pixel_bytes().get_data(), pixbuf.get_rowstride()
    # The last row has no padding, so a plain reshape by stride can fail.
    return np.ndarray((height, width, channels), np.uint8, buffer=data, strides=(stride, channels, 1))


def block_means(pixels, area, block):
    """Average color of each block of a pixel area, as (rows, columns, channels) bytes.

    area is (x, y, width, height) and may reach outside the image; the blocks
    count from its corner, and only pixels inside the image are averaged.
    Returns the blocks and the pixel position of the first one, or None.
    """
    x, y, w, h = area
    height, width = pixels.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, width), min(y + h, height)
    if x1 <= x0 or y1 <= y0:
        return None
    first_x, first_y = x + (x0 - x) // block * block, y + (y0 - y) // block * block
    columns = np.maximum(np.arange(first_x, x1, block), x0) - x0
    rows = np.maximum(np.arange(first_y, y1, block), y0) - y0
    sums = np.add.reduceat(pixels[y0:y1, x0:x1].astype(np.uint32), columns, axis=1)
    sums = np.add.reduceat(sums, rows, axis=0)
    counts = np.diff(np.append(rows, y1 - y0))[:, None] * np.diff(np.append(columns, x1 - x0))[None, :]
    return ((sums + counts[..., None] // 2) // counts[..., None]).astype(np.uint8), (first_x, first_y)


def block_pixels(block, scale):
    return max(2, round(block * scale))


def touched_blocks(annotation, origin, scale, first, shape, block):
    """Which blocks a painted pixelation changes, as a (rows, columns) mask; None means all.

    origin is the image's corner in the annotation's coordinates and first the
    pixel position of the first block. Every block the stroke touches counts.
    """
    if not annotation.points:
        return None
    rows, columns = shape
    xs = first[0] + (np.arange(columns) + .5) * block
    ys = (first[1] + (np.arange(rows) + .5) * block)[:, None]
    points = [((x - origin[0]) * scale[0], (y - origin[1]) * scale[1]) for x, y in annotation.points]
    reach = annotation.width / 2 * max(scale) + block * .71  # Half a block's diagonal.
    mask = np.zeros(shape, bool)
    for (x0, y0), (x1, y1) in zip(points, points[1:] or points):
        # Only the blocks around this piece of the stroke.
        left, right = np.searchsorted(xs, (min(x0, x1) - reach, max(x0, x1) + reach))
        top, bottom = np.searchsorted(ys[:, 0], (min(y0, y1) - reach, max(y0, y1) + reach))
        near_x, near_y = xs[left:right] - x0, ys[top:bottom] - y0
        dx, dy = x1 - x0, y1 - y0
        along = np.clip((near_x * dx + near_y * dy) / ((dx * dx + dy * dy) or 1), 0, 1)
        mask[top:bottom, left:right] |= (near_x - along * dx) ** 2 + (near_y - along * dy) ** 2 <= reach ** 2
    return mask


def pixelate(surface, annotation, origin, scale):
    """Replace the annotation's part of a cairo surface with blocks."""
    local = Rect(annotation.rect.x - origin[0], annotation.rect.y - origin[1], annotation.rect.w, annotation.rect.h)
    area, block = cover_pixels(local, *scale), block_pixels(annotation.block, scale[0])
    surface.flush()
    pixels = np.ndarray((surface.get_height(), surface.get_width(), 4), np.uint8,
                        buffer=surface.get_data(), strides=(surface.get_stride(), 4, 1))
    blocks = block_means(pixels, area, block)
    if blocks is None:
        return
    blocks, (first_x, first_y) = blocks
    mask = touched_blocks(annotation, origin, scale, (first_x, first_y), blocks.shape[:2], block)
    x, y, w, h = area
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, pixels.shape[1]), min(y + h, pixels.shape[0])
    index = (np.arange(y0, y1) - first_y)[:, None] // block, (np.arange(x0, x1) - first_x)[None, :] // block
    if mask is None:
        pixels[y0:y1, x0:x1] = blocks[index]
    else:
        changed = mask[index]
        pixels[y0:y1, x0:x1][changed] = blocks[index][changed]
    surface.mark_dirty()


def remove_white_background(surface):
    """Copy to ARGB32 and clear exact white pixels, preserving all other pixels."""
    result = cairo.ImageSurface(cairo.FORMAT_ARGB32, surface.get_width(), surface.get_height())
    context = cairo.Context(result)
    context.set_source_surface(surface)
    context.paint()
    result.flush()
    # Cairo's native-endian ARGB32 is a premultiplied 0xAARRGGBB word.
    pixels = np.ndarray((result.get_height(), result.get_width()), dtype=np.uint32,
                        buffer=result.get_data(), strides=(result.get_stride(), 4))
    alpha = pixels >> 24
    white = (alpha > 0) & ((pixels & 0xffffff) == alpha * 0x010101)
    pixels[white] = 0
    result.mark_dirty()
    return result


def render(selection, outputs, pixbufs, annotations=(), base=None, remove_white=False):
    """PNG bytes of the selection with annotations painted on.

    base is an optional cairo surface that replaces the captured pixels, such
    as the selection rendered again from its PDF; annotations scale to its size.
    remove_white clears exact white pixels after painting annotations.
    """
    if base is None:
        image = crop(selection, outputs, pixbufs)
        if not annotations and not remove_white:
            _, data = image.save_to_bufferv('png', [], [])
            return data
        _, data = image.save_to_bufferv('png', ['compression'], ['0'])
        base = cairo.ImageSurface.create_from_png(io.BytesIO(data))
    surface = base
    width, height = surface.get_width(), surface.get_height()
    scale_x, scale_y = width / selection.w, height / selection.h
    for annotation in annotations:  # Before the others: they stay on top, whatever the order.
        if isinstance(annotation, Pixelate):
            pixelate(surface, annotation, (selection.x, selection.y), (scale_x, scale_y))
    context = cairo.Context(surface)
    for annotation in annotations:
        if isinstance(annotation, Pixelate):
            continue
        context.set_source_rgb(*annotation.color)
        if isinstance(annotation, Box):
            local = Rect(annotation.rect.x - selection.x, annotation.rect.y - selection.y,
                         annotation.rect.w, annotation.rect.h)
            context.set_antialias(cairo.ANTIALIAS_NONE)
            context.rectangle(*cover_pixels(local, scale_x, scale_y))
            context.fill()
        elif isinstance(annotation, Outline):
            context.save()
            context.set_antialias(cairo.ANTIALIAS_DEFAULT)
            context.scale(scale_x, scale_y)
            context.translate(-selection.x, -selection.y)
            context.set_line_width(annotation.width)
            context.set_line_join(cairo.LINE_JOIN_MITER)
            path = annotation.path
            context.rectangle(path.x, path.y, path.w, path.h)
            context.stroke()
            context.restore()
        elif isinstance(annotation, (Stroke, Arrow)):
            shape = annotation.shape if isinstance(annotation, Arrow) else None
            if isinstance(annotation, Arrow) and not shape:
                continue
            context.save()
            context.set_antialias(cairo.ANTIALIAS_DEFAULT)
            context.scale(scale_x, scale_y)
            context.translate(-selection.x, -selection.y)
            context.set_line_width(annotation.width)
            context.set_line_cap(cairo.LINE_CAP_BUTT if shape else cairo.LINE_CAP_ROUND)
            context.set_line_join(cairo.LINE_JOIN_ROUND)
            (x, y), *rest = shape[0] if shape else annotation.points
            context.move_to(x, y)
            for x, y in rest or [(x, y)]:  # A single click still leaves a dot.
                context.line_to(x, y)
            context.stroke()
            if shape:
                context.move_to(*shape[1][0])
                for point in shape[1][1:]:
                    context.line_to(*point)
                context.close_path()
                context.fill()
            context.restore()
    if remove_white:
        surface = remove_white_background(surface)
    buffer = io.BytesIO()
    surface.write_to_png(buffer)
    return buffer.getvalue()
