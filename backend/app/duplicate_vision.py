from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image


VERSION = 1
FEATURE_SIDE = 960
POINTS_PER_CELL = 8
PROJECTIONS = np.random.default_rng(7142).standard_normal((128, 60)).astype(np.float32)
PROJECTIONS -= PROJECTIONS.mean(axis=0)


@dataclass
class Features:
    rect: tuple
    trimmed_hash: str | None
    points: np.ndarray
    descriptors: np.ndarray

    def words(self):
        bits = self.descriptors.astype(np.float32) @ PROJECTIONS > 0
        packed = bits.reshape(-1, 3, 20).astype(np.int32) @ (1 << np.arange(20, dtype=np.int32))
        return np.unique(packed + np.arange(3) * (1 << 20)).tolist()


@dataclass
class Match:
    kind: str
    score: float | None = None
    rects: tuple | None = None


def bounds(pixels):
    height, width = pixels.shape[:2]
    return (0, 0, width, height)


def crop(pixels, rect):
    left, top, right, bottom = rect
    return pixels[top:bottom, left:right]


def border_width(lines):
    color = np.median(lines[0], axis=0).astype(np.int16)
    count = 0
    for line in lines:
        delta = np.abs(line.astype(np.int16) - color).max(axis=1)
        if delta.max() > 32 or np.count_nonzero(delta > 10) > len(line) * .005:
            break
        count += 1
    return count if count >= 3 else 0


def content_rect(pixels):
    height, width = pixels.shape[:2]
    top, bottom = border_width(pixels), height - border_width(pixels[::-1])
    if bottom - top < 16:
        return bounds(pixels)
    columns = pixels[top:bottom].swapaxes(0, 1)
    left, right = border_width(columns), width - border_width(columns[::-1])
    return (left, top, right, bottom) if right - left >= 16 else bounds(pixels)


def extract(pixels):
    from .vision import image_phash

    rect = content_rect(pixels)
    trimmed = image_phash(Image.fromarray(crop(pixels, rect))) if rect != bounds(pixels) else None
    scale = min(1, FEATURE_SIDE / max(pixels.shape[:2]))
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    points, descriptors = cv2.SIFT_create(nfeatures=1000).detectAndCompute(gray, None)
    if descriptors is None:
        return Features(rect, trimmed, np.empty((0, 2), np.float32), np.empty((0, 128), np.uint8))
    cells = {}
    for index, point in enumerate(points):
        cell = (int(4 * point.pt[0] / gray.shape[1]), int(4 * point.pt[1] / gray.shape[0]))
        cells.setdefault(cell, []).append(index)
    indices = [index for cell in cells.values() for index in sorted(cell, key=lambda idx: -points[idx].response)[:POINTS_PER_CELL]]
    coords = np.array([points[index].pt for index in indices], dtype=np.float32) / scale
    return Features(rect, trimmed, coords, descriptors[indices].astype(np.uint8))


def geometry(first, second, shapes):
    if min(len(first.points), len(second.points)) < 8:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(first.descriptors, second.descriptors, k=2)
    good = [best for best, other in pairs if best.distance < .76 * other.distance]
    if len({match.trainIdx for match in good}) < 8:
        return None
    source = first.points[[match.queryIdx for match in good]]
    target = second.points[[match.trainIdx for match in good]]
    tolerance = 2 * max(1, max(shapes[1]) / FEATURE_SIDE)
    matrix, mask = cv2.estimateAffinePartial2D(source, target, ransacReprojThreshold=tolerance)
    if matrix is None or matrix[0, 0] <= 0 or abs(matrix[1, 0]) > .012 * matrix[0, 0]:
        return None
    indices = mask.ravel().astype(bool)
    source, target = source[indices], target[indices]
    if len(source) < 8:
        return None
    centered = source - source.mean(axis=0)
    scale = float((centered * (target - target.mean(axis=0))).sum() / max(1, (centered ** 2).sum()))
    if scale <= 0:
        return None
    offset = np.median(target - scale * source, axis=0)
    size_a, size_b = (np.array(shape[::-1]) for shape in shapes)
    start = np.maximum(0, -offset / scale)
    end = np.minimum(size_a, (size_b - offset) / scale)
    extent = end - start
    if extent.min() < 16 or extent.prod() < .93 * min(size_a.prod(), size_b.prod() / scale ** 2):
        return None
    if cv2.contourArea(cv2.convexHull(source)) < .08 * extent.prod():
        return None
    rect_a = np.rint(np.r_[start, end]).astype(int)
    rect_b = np.clip(np.rint(np.r_[scale * start + offset, scale * end + offset]), 0, np.tile(size_b, 2)).astype(int)
    return tuple(rect_a.tolist()), tuple(rect_b.tolist())


def ssim_map(left, right):
    left = left.astype(np.float32)
    right = right.astype(np.float32)
    def mean(values):
        return cv2.boxFilter(values, -1, (7, 7))
    avg_left, avg_right = mean(left), mean(right)
    product = avg_left * avg_right
    squares = avg_left ** 2 + avg_right ** 2
    return ((2 * product + 6.5025) * (2 * (mean(left * right) - product) + 58.5225) /
            ((squares + 6.5025) * (np.maximum(0, mean(left ** 2 + right ** 2) - squares) + 58.5225)))


def compare(left, right, rects, kind):
    left, right = crop(left, rects[0]), crop(right, rects[1])
    height, width = np.minimum(left.shape[:2], right.shape[:2]).tolist()
    if min(height, width) < 7:
        return Match('uncertain')
    if abs(left.shape[1] * right.shape[0] / (left.shape[0] * right.shape[1]) - 1) > .025:
        return Match('uncertain')
    left, right = [cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA) for image in (left, right)]
    if np.array_equal(left, right):
        return Match(kind, 1., rects)
    total = 0.
    for top in range(0, height, 384):
        for start in range(0, width, 384):
            end, bottom = min(width, start + 384), min(height, top + 384)
            area = (max(0, start - 16), max(0, top - 16), min(width, end + 16), min(height, bottom + 16))
            first, second = crop(left, area), crop(right, area)
            gray_a, gray_b = [cv2.cvtColor(image, cv2.COLOR_RGB2GRAY) for image in (first, second)]
            fine = ssim_map(gray_a, gray_b)
            coarse = ssim_map(cv2.pyrDown(gray_a), cv2.pyrDown(gray_b))
            coarse = cv2.resize(coarse, (fine.shape[1], fine.shape[0]))
            color_delta = cv2.absdiff(cv2.blur(first, (5, 5)), cv2.blur(second, (5, 5))).max(axis=2)
            changed = (((fine < .72) & (coarse < .80) & (color_delta > 10)) | (color_delta > 45)).astype(np.uint8)
            if np.count_nonzero(changed) >= 30:
                stats = cv2.connectedComponentsWithStats(changed)[2][1:]
                if np.any(stats[:, cv2.CC_STAT_AREA] >= 30):
                    return Match('different')
            total += fine[top-area[1]:bottom-area[1], start-area[0]:end-area[0]].sum(dtype=np.float64)
    score = float(np.clip(total / (width * height), -1, 1))
    return Match(kind, score, rects) if score >= .82 else Match('uncertain')


def only_border(pixels, rect):
    left, top, right, bottom = rect
    bands = [pixels[:top], pixels[bottom:][::-1], pixels[top:bottom, :left].swapaxes(0, 1),
             pixels[top:bottom, right:][:, ::-1].swapaxes(0, 1)]
    for band in bands:
        if not band.size:
            continue
        if len(band) < 3:
            return False
        color = np.median(band[0], axis=0).astype(np.int16)
        delta = np.abs(band.astype(np.int16) - color).max(axis=2)
        if delta.max() > 65 or delta[:-2].max() > 32 or delta.mean() > 3:
            return False
    return True


def verify(left, right, first, second, aligned=None):
    whole = (bounds(left), bounds(right))
    rects = (first.rect, second.rect)
    result = compare(left, right, whole, 'whole')
    if result.score is not None:
        return result
    if rects != whole:
        padded = compare(left, right, rects, 'padding')
        if padded.score is not None:
            return padded
    aligned = aligned or geometry(first, second, (left.shape[:2], right.shape[:2]))
    if aligned and aligned != whole:
        kind = 'padding' if only_border(left, aligned[0]) and only_border(right, aligned[1]) else 'crop'
        return compare(left, right, aligned, kind)
    if aligned:
        return result
    if whole == rects and result.kind == 'different':
        coarse_left, coarse_right = [cv2.resize(image, (32, 32), interpolation=cv2.INTER_AREA) for image in (left, right)]
        if cv2.absdiff(coarse_left, coarse_right).mean() < 8:
            return result
    return Match('uncertain')
