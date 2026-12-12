from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image


FEATURE_VERSION = 1
VERSION = 4
PHASH_CANDIDATE_DISTANCE = 10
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
    edits: tuple[str, ...] = ()

    @property
    def tags(self):
        return [self.kind, *self.edits]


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


def descriptor_matches(first, second):
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(first.descriptors, second.descriptors, k=2)
    return [best for best, other in pairs if best.distance < .76 * other.distance]


def geometry(first, second, shapes):
    if min(len(first.points), len(second.points)) < 8:
        return None
    good = descriptor_matches(first, second)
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
    if score < .82:
        return Match('uncertain')
    # A mild color cast can pass the structural check at full resolution.
    size = comparison_size(left, right)
    toned = False
    if min(size) >= 32:
        previews = [cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in (left, right)]
        _, toned = correct_tone(*previews)
    return Match(kind, score, rects, ('filter',) if toned else ())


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


def comparison_size(left, right):
    height, width = np.minimum(left.shape[:2], right.shape[:2])
    scale = min(1., 960 / max(height, width))
    return tuple(max(1, round(n * scale)) for n in (width, height))


def tone_lut(source_rgb, target_rgb):
    curves = []
    for source, target in zip(source_rgb.T, target_rgb.T):
        # Paired medians reject local occlusion even in the highlights.
        order = np.argsort(source)
        groups = np.split(order, np.flatnonzero(np.diff(source[order] // 8)) + 1)
        levels = [(np.median(source[group]), np.median(target[group])) for group in groups if len(group) >= 4]
        if len(levels) < 4:
            return None
        x, y = np.array(levels).T
        unique, indices = np.unique(x, return_index=True)
        if np.any(np.diff(y[indices]) < -5):
            return None
        curves.append(np.interp(np.arange(256), unique, y[indices]))
    return np.stack(curves, axis=1).round().astype('uint8')[None, :, :]


def correct_tone(left, right):
    # Average small neighborhoods so resizing and JPEG noise do not dominate
    # the fit. Validate on interleaved samples outside the fitting set.
    a, b = [cv2.blur(im, (5, 5))[::4, ::4].reshape(-1, 3) for im in (left, right)]
    src, dst = a[::2], b[::2]
    probe, target = a[1::2], b[1::2]
    def error(values):
        return np.minimum(np.abs(values.astype(float) - target), 32).mean()

    before = error(probe)
    if before < 4 or min(src.std(axis=0).max(), dst.std(axis=0).max()) < 12:
        return left, False

    def fit_error(prediction):
        adjustment = np.abs(prediction.astype(float) - probe).max(axis=1)
        return error(prediction) if np.median(adjustment) >= 4 else np.inf

    lut = tone_lut(src, dst)
    curve_error = fit_error(lut[0, probe, np.arange(3)]) if lut is not None else np.inf

    # Saturation and white balance can mix channels. Refit after excluding
    # poorly predicted pixels (e.g. a caption or clipped highlights).
    design = np.column_stack((src, np.ones(len(src))))
    matrix = np.linalg.lstsq(design, dst, rcond=None)[0]
    residual = np.abs(design @ matrix - dst).mean(axis=1)
    keep = residual <= max(3, 2.5 * np.median(residual))
    matrix = np.linalg.lstsq(design[keep], dst[keep], rcond=None)[0]
    prediction = np.clip(probe @ matrix[:3] + matrix[3], 0, 255)
    if fit_error(prediction) < min(curve_error, .60 * before):
        return cv2.transform(left, matrix.T), True
    if curve_error < .60 * before:
        return cv2.LUT(left, lut), True
    return left, False


def moving_subject(gray_a, gray_b, changed):
    # Track corners around the unexplained area. Require a returning track,
    # a better local photometric fit, and several nearby, concordant vectors.
    mask = cv2.dilate(changed.astype('uint8'), np.ones((11, 11), np.uint8))
    points = cv2.goodFeaturesToTrack(gray_a, 180, .012, 3, mask=mask)
    if points is None or len(points) < 3:
        return False
    forward, ok, error = cv2.calcOpticalFlowPyrLK(gray_a, gray_b, points, None)
    back, reverse_ok, _ = cv2.calcOpticalFlowPyrLK(gray_b, gray_a, forward, None)
    vectors = (forward - points).reshape(-1, 2)
    valid = ((ok & reverse_ok).ravel().astype(bool) & (error.ravel() < 16)
             & (np.linalg.norm((back - points).reshape(-1, 2), axis=1) < .9)
             & (np.linalg.norm(vectors, axis=1) > 1.7))
    origins, motions = [], []
    for point, dest, vec in zip(points[valid, 0], forward[valid, 0], vectors[valid]):
        patch = cv2.getRectSubPix(gray_a, (9, 9), point)
        fixed = cv2.getRectSubPix(gray_b, (9, 9), point)
        moved = cv2.getRectSubPix(gray_b, (9, 9), dest)
        if cv2.absdiff(patch, moved).mean() + 3 < .7 * cv2.absdiff(patch, fixed).mean():
            origins.append(point)
            motions.append(vec)
    return any(np.count_nonzero((np.linalg.norm(np.asarray(origins) - point, axis=1) < 75)
                                & (np.linalg.norm(np.asarray(motions) - vec, axis=1) < 2)) >= 3
               for point, vec in zip(origins, motions))


def distributed_mismatch(gray_a, gray_b, similarity):
    # Require mutually textured, structurally inconsistent regions spread
    # across the image. Flat backgrounds provide no negative evidence.
    poor = []
    for a, b, score in zip(*(np.array_split(im, 3) for im in (gray_a, gray_b, similarity))):
        row = []
        for x, y, s in zip(*(np.array_split(im, 3, axis=1) for im in (a, b, score))):
            row.append(min(x.std(), y.std()) > 18 and np.mean(s < .45) > .60)
        poor.append(row)
    return np.sum(poor) >= 6 and np.all(np.any(poor, axis=0)) and np.all(np.any(poor, axis=1))


def unregistered_match(first, second):
    if min(len(first.points), len(second.points)) < 64:
        return Match('no_geometry')
    forward = {(m.queryIdx, m.trainIdx) for m in descriptor_matches(first, second)}
    reverse = {(m.trainIdx, m.queryIdx) for m in descriptor_matches(second, first)}
    return Match('distinct' if len(forward & reverse) <= 2 else 'no_geometry')


def edited_match(left, right, rects, kind):
    crops = [crop(image, rect) for image, rect in zip((left, right), rects)]
    crops.sort(key=lambda im: im.size, reverse=True)
    size = comparison_size(*crops)
    if min(size) < 32:
        return Match('uncertain')
    a, b = [cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in crops]
    corrected, toned = correct_tone(a, b)
    gray_a, gray_b = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in (corrected, b)]
    similarity = ssim_map(gray_a, gray_b)
    if distributed_mismatch(gray_a, gray_b, similarity):
        return Match('distinct')

    delta = cv2.absdiff(corrected, b).max(axis=2)
    changed = ((similarity < .82) & (delta > 12)) | (delta > 46)
    smooth_a, smooth_b = [cv2.GaussianBlur(gray, (5, 5), 1.25) for gray in (gray_a, gray_b)]
    coarse_similarity = ssim_map(smooth_a, smooth_b)
    coarse_change = (coarse_similarity < .88) | (cv2.absdiff(smooth_a, smooth_b) > 14)
    # Keep edge discrepancies independent of interior graphics. Use a narrow
    # perimeter so a moving hand near the edge still has to match.
    edge = np.ones(changed.shape, bool)
    band = max(1, round(min(size) * .012))
    edge[band:-band, band:-band] = False
    edits = ['filter'] if toned else []
    if np.count_nonzero(changed & coarse_change & edge) >= max(12, edge.sum() * .035):
        edits.append('edge')
    interior = changed & ~edge
    # Added lettering/graphics introduce locally uniform ink over texture.
    # Mask only the changed pixels near that ink, in either direction.
    ink = np.zeros(changed.shape, bool)
    for im in (a, b):
        spread = (cv2.dilate(im, None) - cv2.erode(im, None)).max(axis=2)
        extreme = (im.min(axis=2) >= 237) | (im.max(axis=2) <= 18)
        flat = ((spread < 7) | extreme) & (delta > 30) & interior & coarse_change
        if flat.any():
            colors = im[flat].astype(np.int32) // 16 @ np.array([256, 16, 1])
            common = np.bincount(colors)
            ink[flat] |= common[colors] >= max(12, flat.sum() * .15)
    overlay = np.zeros_like(ink)
    if ink.sum() >= 12 and interior.mean() < .20:
        _, labels, stats, _ = cv2.connectedComponentsWithStats(interior.astype('uint8'))
        votes = np.bincount(labels[ink], minlength=len(stats))
        supported = votes >= np.maximum(6, stats[:, cv2.CC_STAT_AREA] * .15)
        if votes[supported].sum() >= 12:
            overlay = supported[labels]
            edits.append('overlay')
    # Rounding the aligned crop can shift a sharp edge by a fraction of a
    # pixel. Require a difference at the coarser scale as well.
    unexplained = interior & ~overlay & coarse_change
    if toned:
        # A rounded crop can leave a one-pixel fringe along a matching
        # contour. Keep differences outside the other image's local range.
        def outside_neighborhood(source, target):
            return ((cv2.subtract(source, cv2.dilate(target, None)) > 6)
                    | (cv2.subtract(cv2.erode(target, None), source) > 6))
        unexplained &= outside_neighborhood(smooth_a, smooth_b) | outside_neighborhood(smooth_b, smooth_a)
    components = cv2.connectedComponentsWithStats(unexplained.astype('uint8'))[2][1:]
    unresolved = np.any(components[:, cv2.CC_STAT_AREA] >= 12)
    remaining = ~edge & ~overlay
    measured = (similarity + coarse_similarity) / 2 if toned else similarity
    score = float(measured[remaining].mean()) if remaining.any() else 0.
    if interior.sum() >= 12 and moving_subject(gray_a, gray_b, interior):
        return Match('burst', rects=rects, edits=tuple(edits))
    if not unresolved and edits and score >= .91 and remaining.mean() >= .65 and gray_b[remaining].std() > 12:
        return Match(kind, score, rects, tuple(edits))
    return Match('uncertain', rects=rects, edits=tuple(edits))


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
    if aligned is None:
        return unregistered_match(first, second)
    if aligned != whole:
        kind = 'padding' if only_border(left, aligned[0]) and only_border(right, aligned[1]) else 'crop'
        strict = compare(left, right, aligned, kind)
        if strict.score is not None:
            return strict
        return edited_match(left, right, aligned, kind)
    return edited_match(left, right, whole, 'whole')
