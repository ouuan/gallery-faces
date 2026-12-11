from io import BytesIO
from math import ceil, floor
from typing import NamedTuple

import numpy as np
from PIL import ExifTags, Image, ImageOps


def proportional(length, numerator, denominator):
    return max(1, (2 * length * numerator + denominator) // (2 * denominator))


def dimensions(size, width, height):
    source_width, source_height = size
    if width is None:
        height = min(height, source_height)
        return size, (proportional(source_width, height, source_height), height)
    if height is None:
        width = min(width, source_width)
        return size, (width, proportional(source_height, width, source_width))
    if source_width * height > source_height * width:
        crop = proportional(source_height, width, height), source_height
    else:
        crop = source_width, proportional(source_width, height, width)
    return crop, (min(width, crop[0]), min(height, crop[1]))


class TierScore(NamedTuple):
    count: np.ndarray
    partial_area: np.ndarray
    full_area: np.ndarray
    margin: np.ndarray
    balance: np.ndarray
    nearest: np.ndarray


def score_tier(starts, ends, length, faces):
    count = np.zeros_like(starts)
    partial_area = np.zeros_like(starts)
    full_area = np.zeros_like(starts)
    left_margin = np.ones(starts.shape)
    right_margin = np.ones(starts.shape)
    nearest = np.full_like(starts, 2 * length + 1)
    for left, right, thickness in faces:
        span = right - left
        overlap = np.maximum(0, np.minimum(ends, right) - np.maximum(starts, left))
        full = overlap == span
        count += full
        full_area += full * (span * thickness)
        partial_area += np.where(full, 0, overlap * thickness)
        distance = np.abs(starts + ends - (left + right))
        np.minimum(nearest, distance, where=overlap > 0, out=nearest)
        if left > 0:
            np.minimum(left_margin, (left - starts) / min(span / 2, left), where=full, out=left_margin)
        if right < length:
            np.minimum(right_margin, (ends - right) / min(span / 2, length - right), where=full, out=right_margin)
    return TierScore(count, partial_area, full_area, np.minimum(left_margin, right_margin),
                     -np.abs(left_margin - right_margin), nearest)


def window_scores(starts, length, window, tiers):
    ends = starts + window
    scores = [score_tier(starts, ends, length, faces) for faces in tiers]
    for index, score in enumerate(scores):
        yield from (score.count, score.partial_area, score.full_area)
        for lower in scores[index + 1:]:
            yield np.where(score.count > 0, lower.count, 0)
        yield from (score.margin, score.balance)
    nearest = np.zeros_like(starts)
    for score in reversed(scores):
        nearest = np.where(score.partial_area > 0, score.nearest, nearest)
    yield np.where(sum(score.count for score in scores) == 0, -nearest, 0)
    yield -np.abs(starts + ends - length)
    yield -starts


def best_start(length, window, tiers):
    if not any(tiers):
        return (length - window) // 2
    best = None
    for first in range(0, length - window + 1, 8192):
        starts = np.arange(first, min(first + 8192, length - window + 1))
        indices = np.arange(starts.size)
        key = []
        for values in window_scores(starts, length, window, tiers):
            remaining = values[indices]
            maximum = remaining.max()
            key.append(maximum)
            if indices.size > 1:
                indices = indices[remaining == maximum]
        if best is None or key > best:
            best, winner = key, int(starts[indices[0]])
    return winner


def crop_box(size, crop, reference_size, faces, selected):
    vertical = crop[1] < size[1]
    tiers = [[], [], []]
    selected = set(selected)
    for box, person in faces:
        intervals = []
        for start, extent, length, reference in zip(box[:2], box[2:], size, reference_size):
            intervals.append((max(0, floor(start * length / reference)),
                              min(length, ceil((start + extent) * length / reference))))
        if any(end <= start for start, end in intervals):
            continue
        (left, right), (top, bottom) = reversed(intervals) if vertical else intervals
        tier = 2 if person is None else int(bool(selected) and person not in selected)
        tiers[tier].append((left, right, bottom - top))
    axis = 1 if vertical else 0
    start = best_start(size[axis], crop[axis], tiers)
    left, top = (0, start) if vertical else (start, 0)
    return left, top, left + crop[0], top + crop[1]


def render(path, width, height, reference_size, selected, load_faces):
    with Image.open(path) as source:
        orientation = source.getexif().get(ExifTags.Base.Orientation)
        size = source.size[::-1] if orientation in (5, 6, 7, 8) else source.size
        crop, output_size = dimensions(size, width, height)
        if size == crop == output_size:
            return None
        box = crop_box(size, crop, reference_size, load_faces(), selected) if crop != size else None
        ImageOps.exif_transpose(source, in_place=True)
        image = source.crop(box) if box is not None else source
        transparent = image.has_transparency_data
        mode = 'RGBA' if transparent else 'RGB'
        if image.mode != mode:
            image = image.convert(mode)
        result = image.resize(output_size, Image.Resampling.LANCZOS) if image.size != output_size else image
        with BytesIO() as output:
            if transparent:
                result.save(output, format='PNG')
                return output.getvalue(), 'image/png'
            result.save(output, format='JPEG', quality=90)
            return output.getvalue(), 'image/jpeg'
