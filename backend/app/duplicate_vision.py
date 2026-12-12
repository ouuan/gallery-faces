from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image


FEATURE_VERSION = 1
VERSION = 6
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

    def mirrored_descriptors(self):
        # In the SIFT keypoint frame a reflection reverses rows and gradient angles.
        cells = self.descriptors.reshape(-1, 4, 4, 8)
        return cells[:, ::-1].take([0, 7, 6, 5, 4, 3, 2, 1], axis=3).reshape(-1, 128)

    def words(self, *, mirrored=False):
        descriptors = self.mirrored_descriptors() if mirrored else self.descriptors
        bits = descriptors.astype(np.float32) @ PROJECTIONS > 0
        packed = bits.reshape(-1, 3, 20).astype(np.int32) @ (1 << np.arange(20, dtype=np.int32))
        return np.unique(packed + np.arange(3) * (1 << 20)).tolist()


@dataclass
class Match:
    tags: list[str]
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


def descriptor_matches(first, second):
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(first.descriptors, second.descriptors, k=2)
    return [best for best, other in pairs if best.distance < .76 * other.distance]


def registration(first, second, shapes):
    if min(len(first.points), len(second.points)) < 8:
        return None
    good = descriptor_matches(first, second)
    if len({match.trainIdx for match in good}) < 8:
        return None
    source = first.points[[match.queryIdx for match in good]]
    target = second.points[[match.trainIdx for match in good]]
    tolerance = 2 * max(1, max(shapes[1]) / FEATURE_SIDE)
    matrix, mask = cv2.estimateAffinePartial2D(source, target, ransacReprojThreshold=tolerance)
    if matrix is None:
        return None
    indices = mask.ravel().astype(bool)
    source, target = source[indices], target[indices]
    if len(source) < 8:
        return None
    return matrix, source, target


def axis_geometry(source, target, shapes):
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
    if np.any(rect_b[2:] <= rect_b[:2]):
        return None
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


def compare(left, right, rects, transforms):
    left, right = crop(left, rects[0]), crop(right, rects[1])
    height, width = np.minimum(left.shape[:2], right.shape[:2]).tolist()
    left, right = [cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA) for image in (left, right)]
    if np.array_equal(left, right):
        return Match(transforms, 1., rects)
    total = 0.
    local_difference = False
    for top in range(0, height, 384):
        for start in range(0, width, 384):
            end, bottom = min(width, start + 384), min(height, top + 384)
            area = (max(0, start - 16), max(0, top - 16), min(width, end + 16), min(height, bottom + 16))
            first, second = crop(left, area), crop(right, area)
            gray_a, gray_b = [cv2.cvtColor(image, cv2.COLOR_RGB2GRAY) for image in (first, second)]
            fine = ssim_map(gray_a, gray_b)
            coarse = cv2.resize(ssim_map(cv2.pyrDown(gray_a), cv2.pyrDown(gray_b)),
                                (fine.shape[1], fine.shape[0]))
            color_delta = cv2.absdiff(cv2.blur(first, (5, 5)), cv2.blur(second, (5, 5))).max(axis=2)
            changed = (((fine < .72) & (coarse < .80) & (color_delta > 10)) | (color_delta > 45)).astype(np.uint8)
            if np.count_nonzero(changed) >= 30:
                stats = cv2.connectedComponentsWithStats(changed)[2][1:]
                local_difference |= bool(np.any(stats[:, cv2.CC_STAT_AREA] >= 30))
            total += fine[top-area[1]:bottom-area[1], start-area[0]:end-area[0]].sum(dtype=np.float64)
    score = float(np.clip(total / (width * height), -1, 1))
    if score < .82 or local_difference:
        return Match(['uncertain'], score, rects)
    # A mild color cast can pass the structural check at full resolution.
    size = comparison_size(left, right)
    toned = False
    if min(size) >= 32:
        previews = [cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in (left, right)]
        _, toned = correct_tone(*previews)
    return Match(transforms + ['filter'] if toned else transforms, score, rects)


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


def correct_tone(left, right, valid=None):
    # Average small neighborhoods so resizing and JPEG noise do not dominate
    # the fit. Validate on interleaved samples outside the fitting set.
    a, b = [cv2.blur(im, (5, 5))[::4, ::4].reshape(-1, 3) for im in (left, right)]
    if valid is not None:
        a, b = (samples[valid[::4, ::4].ravel()] for samples in (a, b))
    if len(a) < 8:
        return left, False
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


def unregistered_match(first, second, score):
    if min(len(first.points), len(second.points)) < 64:
        return Match(['no_geometry'], score)
    forward = {(m.queryIdx, m.trainIdx) for m in descriptor_matches(first, second)}
    reverse = {(m.trainIdx, m.queryIdx) for m in descriptor_matches(second, first)}
    return Match(['distinct'] if len(forward & reverse) <= 2 else ['no_geometry'], score)


def edited_match(left, right, rects, transforms, valid=None):
    crops = [crop(image, rect) for image, rect in zip((left, right), rects)]
    crops.sort(key=lambda im: im.size, reverse=True)
    size = comparison_size(*crops)
    a, b = [cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in crops]
    corrected, toned = correct_tone(a, b, valid)
    gray_a, gray_b = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in (corrected, b)]
    similarity = ssim_map(gray_a, gray_b)
    if valid is None and distributed_mismatch(gray_a, gray_b, similarity):
        return Match(['distinct', *transforms], float(np.clip(similarity.mean(), -1, 1)))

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
    if valid is not None:
        changed &= valid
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
    if valid is not None:
        remaining &= valid
    measured = (similarity + coarse_similarity) / 2 if toned else similarity
    score = float(measured[remaining].mean()) if remaining.any() else 0.
    if interior.sum() >= 12 and moving_subject(gray_a, gray_b, interior):
        return Match(['burst', *transforms, *edits], score, rects)
    if valid is not None and score >= .82 and not unresolved:
        return Match([*(transforms or ['whole']), *edits], score, rects)
    fraction = remaining.sum() / valid.sum() if valid is not None else remaining.mean()
    if not unresolved and edits and score >= .91 and fraction >= .65 and gray_b[remaining].std() > 12:
        return Match([*(transforms or ['whole']), *edits], score, rects)
    return Match(['uncertain', *transforms, *edits], score, rects)


def intersect_content(aligned, rects):
    # A border can cover content inside the other frame (a crop followed
    # by padding). Intersect content rectangles in aligned coordinates.
    ranges = np.asarray(aligned)
    starts, spans = ranges[:, :2], ranges[:, 2:] - ranges[:, :2]
    relative = (np.asarray(rects) - np.tile(starts, 2)) / np.tile(spans, 2)
    start = np.clip(relative[:, :2].max(axis=0), 0, 1)
    end = np.clip(relative[:, 2:].min(axis=0), 0, 1)
    extent = spans.min(axis=0)
    unequal = np.abs(relative[0] - relative[1]) * np.tile(extent, 2) > 1
    if unequal.any() and np.all((end - start) * extent >= 16):
        clipped = np.rint(np.tile(starts, 2) + np.tile(spans, 2) * np.r_[start, end]).astype(int)
        return tuple(tuple(map(int, rect)) for rect in clipped)
    return aligned


def axis_match(left, right, first, second, aligned):
    whole = (bounds(left), bounds(right))
    rects = (first.rect, second.rect)
    if aligned is None:
        whole_result = compare(left, right, whole, ['whole'])
        if 'uncertain' not in whole_result.tags:
            return whole_result
        if rects != whole:
            padded = compare(left, right, rects, ['padding'])
            if 'uncertain' not in padded.tags:
                return padded
        return unregistered_match(first, second, whole_result.score)

    if rects != whole:
        aligned = intersect_content(aligned, rects)
    transforms = []
    if aligned != whole:
        borders = [only_border(im, rect) for im, rect in zip((left, right), aligned)]
        if not all(borders):
            transforms.append('crop')
        if any(border and rect != full for border, rect, full in zip(borders, aligned, whole)):
            transforms.append('padding')
    strict = compare(left, right, aligned, transforms or ['whole'])
    if 'uncertain' in strict.tags:
        valid = None
        if 'crop' in transforms and 'padding' in transforms:
            # JPEG ringing can leave a narrow fringe just inside the detected border.
            width, height = comparison_size(crop(left, aligned[0]), crop(right, aligned[1]))
            if min(width, height) >= 32:
                valid = np.zeros((height, width), bool)
                valid[8:-8, 8:-8] = True
        return edited_match(left, right, aligned, transforms, valid)
    return strict


def corners(rect):
    x, y, end_x, end_y = rect
    return np.float32([[x, y], [end_x, y], [end_x, end_y], [x, end_y]])


def clipped_content(image, rect, overlap):
    # Expanded rotation canvases can have large uniform triangles outside
    # the intersection. Only count missing original detail as a crop.
    region = crop(image, rect)
    factor = min(1., FEATURE_SIDE / max(region.shape[:2]))
    size = tuple(max(1, round(length * factor)) for length in region.shape[1::-1])
    preview = cv2.resize(region, size, interpolation=cv2.INTER_AREA)
    outside = np.ones(preview.shape[:2], np.uint8)
    vertices = (overlap.reshape(-1, 2) - rect[:2]) * factor
    cv2.fillConvexPoly(outside, np.rint(vertices).astype(np.int32), 0)
    exterior = cv2.erode(outside, np.ones((5, 5), np.uint8)).astype(bool)
    pixels = preview[exterior]
    return bool(len(pixels) and np.ptp(pixels, axis=0).max() > 32)


def aligned_previews(left, right, rects, matrix, scale, polygon):
    # Downsample before warping so high-resolution detail is averaged on both sides.
    target = crop(right, rects[1])
    height, width = target.shape[:2]
    if min(width, height) < 16:
        return None
    factor = min(1., 1 / scale, FEATURE_SIDE / max(width, height))
    size = np.rint(np.array([width, height]) * factor).astype(int)
    if size.min() < 16:
        return None
    b = cv2.resize(target, tuple(size), interpolation=cv2.INTER_AREA)
    source = crop(left, rects[0])
    src_size = np.array(source.shape[1::-1])
    if src_size.min() == 0:
        return None
    reduced = np.maximum(1, np.rint(src_size * min(1., scale * factor))).astype(int)
    source = cv2.resize(source, tuple(reduced), interpolation=cv2.INTER_AREA)

    # Convert from original pixel edges to preview pixel centers.
    target_ratio = size / [width, height]
    linear = matrix[:, :2] * (src_size / reduced) * target_ratio[:, None]
    offset = (matrix[:, :2] @ rects[0][:2] + matrix[:, 2] - rects[1][:2]) * target_ratio
    sample = np.column_stack((linear, offset + .5 * linear.sum(axis=1) - .5))
    a = cv2.warpAffine(source, sample, tuple(size))
    mask = np.zeros(a.shape[:2], np.uint8)
    vertices = (polygon.reshape(-1, 2) - rects[1][:2]) * target_ratio
    cv2.fillConvexPoly(mask, np.rint(vertices).astype(np.int32), 1)
    valid = cv2.erode(mask, np.ones((9, 9), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    if valid.sum() < 64:
        return None
    return a, b, valid


def oriented_match(left, right, first, second, matrix, source, flip, rotation):
    # Work in pixel-edge coordinates for overlap and OpenCV pixel-center
    # coordinates for resampling.
    linear = matrix[:, :2]
    scale = np.linalg.norm(linear[:, 0])
    if not np.isfinite(scale) or scale <= 0:
        return None
    # OpenCV SIFT doubles the detection image before building the pyramid.
    # Its keypoints on that grid have a quarter-pixel origin offset.
    shifts = [max(1., max(im.shape[:2]) / FEATURE_SIDE) * .25 for im in (left, right)]
    matrix[:, 2] += shifts[1] - linear @ np.full(2, shifts[0])
    source_quad = cv2.transform(corners(first.rect)[None], matrix)[0]
    target_quad = corners(second.rect)
    area, polygon = cv2.intersectConvexConvex(source_quad, target_quad)
    areas = [cv2.contourArea(quad) for quad in (source_quad, target_quad)]
    if area < max(256, .45 * min(areas)) or cv2.contourArea(cv2.convexHull(source)) * scale**2 < .08 * area:
        return None
    inverse = cv2.invertAffineTransform(matrix)
    def overlap_rect(poly, rect):
        points = poly.reshape(-1, 2)
        lo = np.maximum(rect[:2], np.rint(points.min(axis=0)))
        hi = np.minimum(rect[2:], np.rint(points.max(axis=0)))
        return tuple(map(int, (*lo, *hi)))
    source_overlap = cv2.transform(polygon, inverse)
    rects = (overlap_rect(source_overlap, first.rect), overlap_rect(polygon, second.rect))
    previews = aligned_previews(left, right, rects, matrix, scale, polygon)
    if previews is None:
        return None
    a, b, valid = previews
    tags = []
    # Use corner displacement to capture clipping even for small rotations.
    both_clipped = all(area < full_area * .999 for full_area in areas)
    for quad, other, tolerance, image, rect, poly in (
        (source_quad, target_quad, scale, left, first.rect, source_overlap),
        (target_quad, source_quad, 1., right, second.rect, polygon),
    ):
        if any(cv2.pointPolygonTest(other, tuple(map(float, pt)), True) < -max(1., tolerance)
               for pt in quad) and (both_clipped or clipped_content(image, rect, poly)):
            tags.append('crop')
            break
    if first.rect != bounds(left) or second.rect != bounds(right):
        # An existing frame shared by both images maps to the same outer bounds.
        outer = cv2.transform(corners(bounds(left))[None], matrix)[0]
        outer_b = corners(bounds(right))
        def tight_canvas(quad, canvas):
            low, high = quad.min(axis=0), quad.max(axis=0)
            return np.allclose(np.r_[low, high], canvas, atol=1.5, rtol=0)
        # Tight, expanded rotation canvases can have uniform corner wedges.
        axis_parallel = min(abs(linear[0])) < .002 * scale
        shared_frame = (axis_parallel and tight_canvas(outer, bounds(right))
                        and tight_canvas(source_quad, second.rect))
        expanded = not axis_parallel and (
            tight_canvas(outer, bounds(right)) or
            tight_canvas(cv2.transform(outer_b[None], inverse)[0], bounds(left)))
        if not shared_frame and not expanded:
            tags.append('padding')
    if rotation:
        tags.append('rotation')
    if flip:
        tags.append('flip')
    if not tags:
        return None
    # Only the true intersection contributes to structural and motion evidence.
    result = edited_match(a, b, (bounds(a), bounds(b)), tags, valid=valid)
    result.rects = rects
    return result


def verify(left, right, first, second):
    shapes = (left.shape[:2], right.shape[:2])
    results = []
    for flip in (False, True):
        features = first
        if flip:
            points = first.points.copy()
            points[:, 0] = left.shape[1] - points[:, 0]
            features = Features(first.rect, None, points, first.mirrored_descriptors())
        fit = registration(features, second, shapes)
        if fit is None:
            continue
        matrix, source, target = fit
        angle = abs(np.degrees(np.arctan2(matrix[1, 0], matrix[0, 0])))
        rotation = (min(angle, 180 - angle) if flip else angle) > .1
        if not rotation and not flip:
            aligned = axis_geometry(source, target, shapes)
            if aligned:
                results.append(axis_match(left, right, first, second, aligned))
                continue
            if first.rect == bounds(left) and second.rect == bounds(right):
                continue
        if flip:
            matrix[:, 2] += matrix[:, 0] * left.shape[1]
            matrix[:, 0] *= -1
        match = oriented_match(left, right, first, second, matrix, source, flip, rotation)
        if match:
            results.append(match)
    if results:
        return max(results, key=lambda r: r.score)
    return axis_match(left, right, first, second, None)
