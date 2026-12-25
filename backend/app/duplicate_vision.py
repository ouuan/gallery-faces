from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from .duplicate_stats import measure


FEATURE_VERSION = 1
VERSION = 13
PHASH_CANDIDATE_DISTANCE = 10
# Keep a wider margin for the pixel fallback than for hash-only retrieval.
PREFILTER_DISTANCE = 20
MIN_DISTINCT_POINTS = 64
MIN_REVIEW_MATCHES = 5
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
    # SVG matrix order, mapping first-image pixel edges to second-image pixel edges.
    matrix: list[float] | None = None


def rect_matrix(rects):
    (x, y, right, bottom), (u, v, end, base) = rects
    sx, sy = (end - u) / (right - x), (base - v) / (bottom - y)
    return [sx, 0., 0., sy, u - sx * x, v - sy * y]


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


@measure('prefilter')
def reject_candidate(first, second, first_hash, second_hash):
    """Screen new pairs only. Weak descriptors alone cannot rule out whole-image matches."""
    if not first_hash or not second_hash or min(len(first.points), len(second.points)) < MIN_DISTINCT_POINTS:
        return False
    for a in (first_hash, first.trimmed_hash):
        for b in (second_hash, second.trimmed_hash):
            if a and b and (int(a, 16) ^ int(b, 16)).bit_count() <= PREFILTER_DISTANCE:
                return False

    # Five distinct targets are necessary for five mutual matches and
    # registration needs at least eight. No reverse match or fit is needed
    # when even this upper bound is too low in both orientations.
    def enough(source):
        return len({m.trainIdx for m in descriptor_matches(source, second)}) >= MIN_REVIEW_MATCHES

    return not enough(first) and not enough(Features(first.rect, None, first.points, first.mirrored_descriptors()))


@measure('registration')
def registration(first, second, shapes):
    if min(len(first.points), len(second.points)) < 8:
        return None
    good = descriptor_matches(first, second)
    target_count = len({match.trainIdx for match in good})
    if target_count < 8:
        return None
    tolerance = 2 * max(1, max(shapes[1]) / FEATURE_SIDE)
    for retry in (False, True):
        if retry:
            # Many-to-one matches can give a collapsed transform the most inliers.
            if target_count == len(good):
                return None
            closest = {}
            for match in good:
                if match.trainIdx not in closest or match.distance < closest[match.trainIdx].distance:
                    closest[match.trainIdx] = match
            good = [match for match in good if closest[match.trainIdx] is match]
        source = first.points[[match.queryIdx for match in good]]
        target = second.points[[match.trainIdx for match in good]]
        matrix, mask = cv2.estimateAffinePartial2D(source, target, ransacReprojThreshold=tolerance)
        if matrix is None:
            return None
        indices = mask.ravel().astype(bool)
        source, target = source[indices], target[indices]
        if len(source) < 8:
            return None
        if all(cv2.contourArea(cv2.convexHull(points)) > 0 for points in (source, target)):
            return matrix, source, target
    return None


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


@measure('ssim')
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


def sampling_agrees(first, second, region):
    # A half-pixel displacement puts a smoothed sample between its value
    # and a neighbor's. Check both directions so added strokes remain visible.
    a, b = [cv2.GaussianBlur(im, (7, 7), 1.5) for im in (first, second)]
    for source, target in ((a, b), (b, a)):
        low = cv2.addWeighted(target, .5, cv2.erode(target, None), .5, 0)
        high = cv2.addWeighted(target, .5, cv2.dilate(target, None), .5, 0)
        outside = cv2.max(cv2.subtract(low, source), cv2.subtract(source, high))
        if np.any(outside[region] > 6):
            return False
    return True


def pixel_score(left, right, *, resampled_crop=False):
    height, width = left.shape[:2]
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
                _, labels, stats, _ = cv2.connectedComponentsWithStats(changed)
                significant = stats[:, cv2.CC_STAT_AREA] >= 30
                significant[0] = False
                if significant.any():
                    local_difference = True
                    if resampled_crop:
                        resampled_crop = sampling_agrees(first, second, significant[labels])
            total += fine[top-area[1]:bottom-area[1], start-area[0]:end-area[0]].sum(dtype=np.float64)
    score = float(np.clip(total / (width * height), -1, 1))
    return score, local_difference, resampled_crop


def compare(left, right, rects, transforms):
    left, right = crop(left, rects[0]), crop(right, rects[1])
    height, width = np.minimum(left.shape[:2], right.shape[:2]).tolist()
    left, right = [cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA) for image in (left, right)]
    if np.array_equal(left, right):
        return Match(transforms, 1., rects), False
    score, local_difference, resampled_crop = pixel_score(left, right, resampled_crop=transforms == ['crop'])
    if score < .82 or local_difference:
        return Match(['uncertain'], score, rects), resampled_crop and local_difference and score >= .91
    # A mild color cast can pass the structural check at full resolution.
    size = comparison_size(left, right)
    toned = False
    if min(size) >= 32:
        previews = [cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in (left, right)]
        _, toned = correct_tone(*previews)
    return Match(transforms + ['filter'] if toned else transforms, score, rects), False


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


def moving_subject(gray_a, gray_b, changed, visible):
    # Track corners around the unexplained area. Require a returning track,
    # a better local photometric fit, and several nearby, concordant vectors.
    mask = cv2.dilate(changed.astype('uint8'), np.ones((11, 11), np.uint8))
    coverage = cv2.boxFilter(visible.astype('uint8'), cv2.CV_16U, (9, 9), normalize=False)
    windows = (visible & (coverage >= 60)).astype('uint8')
    mask &= windows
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
        x, y = np.rint(dest).astype(int)
        if not (0 <= x < windows.shape[1] and 0 <= y < windows.shape[0] and windows[y, x]):
            continue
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


def mutual_match_count(first, second):
    forward = {(m.queryIdx, m.trainIdx) for m in descriptor_matches(first, second)}
    reverse = {(m.trainIdx, m.queryIdx) for m in descriptor_matches(second, first)}
    return len(forward & reverse)


def unregistered_match(first, second, score):
    if score is None or score >= .7 or min(len(first.points), len(second.points)) < MIN_DISTINCT_POINTS:
        return Match(['no_geometry'], score)
    if mutual_match_count(first, second) >= MIN_REVIEW_MATCHES:
        return Match(['no_geometry'], score)
    mirrored = Features(first.rect, None, first.points, first.mirrored_descriptors())
    distinct = mutual_match_count(mirrored, second) < MIN_REVIEW_MATCHES
    return Match(['distinct'] if distinct else ['no_geometry'], score)


def grid_phases(gray, changed, axis):
    # A pixelated region repeats sharp boundaries at the same phase across
    # several cells. Look along each axis before constructing RGB candidates.
    gradients = np.abs(np.diff(gray.astype(np.int16), axis=axis, prepend=np.take(gray, [0], axis=axis)))
    weights = ((gradients > 7) & changed).sum(axis=1 - axis)
    phases = {}
    for width in range(3, min(33, len(weights) // 3 + 1)):
        profile = weights[:len(weights) // width * width].reshape(-1, width).sum(axis=0)
        phase = int(profile.argmax())
        if profile[phase] >= max(12, .45 * profile.sum()):
            phases[width] = phase
    return phases


def detail_loss_mask(left, right, changed, *, whole_frame=False):
    explained = np.zeros_like(changed)
    if not changed.any():
        return explained
    if whole_frame:
        return fit_detail_loss(left, right, changed, whole_frame=True)
    # Join nearby differences so adjacent strokes share convolution and
    # grid estimates. Distant edits can have independent grid origins.
    groups = cv2.dilate(changed.astype('uint8'), np.ones((19, 19), np.uint8))
    contours, _ = cv2.findContours(groups, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)
        region = np.s_[y:y+height, x:x+width]
        if changed[region].sum() < 32:
            continue
        roi = (max(0, x - 32), max(0, y - 32), x + width + 32, y + height + 32)
        changes = np.zeros(crop(changed, roi).shape, bool)
        top, left_edge = y - roi[1], x - roi[0]
        offset = np.s_[top:top + height, left_edge:left_edge + width]
        changes[offset] = changed[region]
        explained[region] |= fit_detail_loss(crop(left, roi), crop(right, roi), changes)[offset]
    return explained


def fit_detail_loss(a, b, changes, *, whole_frame=False):
    result = np.zeros_like(changes)
    before = cv2.cvtColor(cv2.absdiff(a, b), cv2.COLOR_RGB2GRAY)
    kernel = np.ones((9, 9), np.uint8)
    informative = changes & (before >= 8)
    sample_count = cv2.boxFilter(informative.astype('uint8'), cv2.CV_16U, (25, 25), normalize=False)

    def accept(prediction, source, target, variation, radius=15):
        red, green, blue = cv2.split(cv2.absdiff(prediction, target))
        error = cv2.max(red, cv2.max(green, blue))
        close = informative & (error <= 4) & (error <= .3 * before)
        if whole_frame and close.sum() < .80 * informative.sum():
            return
        # Require a neighborhood to improve together. Then admit boundary
        # pixels only where the same model still predicts their actual color.
        good = informative & (error < 10) & (error < .6 * before)
        if np.count_nonzero(good) < 32:
            return
        votes = cv2.boxFilter(good.astype('uint8'), cv2.CV_16U, (11, 11), normalize=False)
        core = (votes >= 32) & (cv2.blur(error, (9, 9)) < 6) & (variation > 10)
        core = cv2.morphologyEx(core.astype('uint8'), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        density = cv2.boxFilter(core, cv2.CV_16U, (17, 17), normalize=False)
        core &= (density >= 60)
        # Resampling and slight misalignment can improve isolated edges under
        # almost any smoothing kernel. Require the same model to reproduce
        # most of the changed colors across a textured patch before extending it.
        agreement = cv2.boxFilter(close.astype('uint8'), cv2.CV_16U, (25, 25), normalize=False)
        verified = (agreement >= 64) & (agreement >= .85 * sample_count)
        core &= cv2.dilate(verified.astype('uint8'), np.ones((25, 25), np.uint8))
        if not core.any():
            return
        supported = cv2.dilate(core, np.ones((2 * radius + 1, 2 * radius + 1), np.uint8)).astype(bool)
        result[:] |= changes & supported & (error <= 16)
        # Selective edits often feather into the unmodified foreground. Near
        # a verified patch check a blend with the original, in all channels.
        boundary = changes & supported & ~result
        original = source[boundary].astype(np.float32)
        shift = prediction[boundary] - original
        observed = target[boundary] - original
        alpha = np.clip((shift * observed).sum(1) / np.maximum(1, (shift * shift).sum(1)), 0, 1)
        result[boundary] |= (alpha >= .12) & (np.abs(observed - alpha[:, None] * shift).max(1) <= 10)

    # Smoothing and pixelation both reduce local fine-scale variation.
    # Use aggregate energy on changed pixels to try the sharper source first.
    grays = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in (a, b)]
    energy = [cv2.absdiff(g, cv2.blur(g, (5, 5))) for g in grays]
    mask = changes.astype('uint8')
    order = sorted((0, 1), key=lambda i: cv2.mean(energy[i], mask=mask)[0], reverse=True)
    for i in order:
        source, target = (a, b) if i == 0 else (b, a)
        eligible = changes & ~result & (energy[i] > energy[1 - i])
        if np.count_nonzero(eligible) < 32:
            continue
        gray = grays[1 - i]
        variation = cv2.dilate(gray, kernel) - cv2.erode(gray, kernel)
        for sigma in (2, 4, 6, 8):
            accept(cv2.GaussianBlur(source, (0, 0), sigma), source, target, variation)
        residual = changes & ~result
        if residual.sum() < 32:
            continue
        rows = grid_phases(gray, residual, 0)
        columns = grid_phases(gray, residual, 1)
        for width in rows.keys() & columns.keys():
            # Block means at each cell's top-left corner on the observed grid.
            averages = cv2.blur(source, (width, width), anchor=(0, 0))
            yy, xx = np.ogrid[:gray.shape[0], :gray.shape[1]]
            iy = np.maximum(0, yy - (yy - rows[width]) % width)
            ix = np.maximum(0, xx - (xx - columns[width]) % width)
            accept(averages[iy, ix], source, target, variation, max(15, 3 * width))
    return result


def edited_match(left, right, rects, transforms, valid=None, *, resampled_crop=False):
    crops = [crop(image, rect) for image, rect in zip((left, right), rects)]
    crops.sort(key=lambda im: im.size, reverse=True)
    size = comparison_size(*crops)
    a, b = [cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in crops]
    corrected, toned = correct_tone(a, b, valid)
    gray_a, gray_b = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in (corrected, b)]
    similarity = ssim_map(gray_a, gray_b)

    red, green, blue = cv2.split(cv2.absdiff(corrected, b))
    delta = cv2.max(red, cv2.max(green, blue))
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
    # Only retire a peripheral difference connected to a uniform frame.
    neutral = np.zeros_like(edge)
    ink_candidates = []
    for image in (a, b):
        spread = cv2.dilate(image, None) - cv2.erode(image, None)
        flat = cv2.inRange(spread, (0, 0, 0), (6, 6, 6)).astype(bool)
        extreme = (cv2.inRange(image, (237, 237, 237), (255, 255, 255))
                   | cv2.inRange(image, (0, 0, 0), (18, 18, 18))).astype(bool)
        neutral |= flat & extreme
        ink_candidates.append(flat | extreme)
    border = cv2.dilate((edge & neutral).astype('uint8'), np.ones((9, 9), np.uint8)).astype(bool)
    if valid is not None and 'padding' in transforms:
        # The common polygon ends at the fitted content frame. Interpolation
        # and the 7-pixel SSIM window can straddle it on either image.
        safe = cv2.erode(valid.astype('uint8'), np.ones((15, 15), np.uint8))
        border |= valid & (safe == 0)
        near_frame = cv2.dilate((edge & neutral).astype('uint8'), np.ones((31, 31), np.uint8)).astype(bool)
        border |= near_frame & (cv2.erode(valid.astype('uint8'), np.ones((31, 31), np.uint8)) == 0)
    interior = changed & ~border
    # Local edits leave matching fine detail elsewhere. When both images
    # differ in sharpness throughout, test one model across the entire overlap.
    detail_a, detail_b = [cv2.subtract(gray, cv2.blur(gray, (5, 5)), dtype=cv2.CV_16S)
                          for gray in (gray_a, gray_b)]
    strength = np.maximum(np.abs(detail_a), np.abs(detail_b))
    textured = (strength > 12) & ~border
    if valid is not None:
        textured &= valid
    shared = textured & (np.abs(detail_a - detail_b) <= strength * .25)
    lost = detail_loss_mask(corrected, b, interior & coarse_change,
                            whole_frame=shared.sum() < max(32, .20 * textured.sum()))
    if lost.any():
        edits.append('blur')
    elif valid is None and distributed_mismatch(gray_a, gray_b, similarity):
        return Match(['distinct', *transforms], float(np.clip(similarity.mean(), -1, 1)))
    interior &= ~lost
    # Added lettering/graphics introduce locally uniform ink over texture.
    # Mask only the changed pixels near that ink, in either direction.
    ink = np.zeros(changed.shape, bool)
    for im, candidates in zip((a, b), ink_candidates):
        flat = candidates & (delta > 30) & interior & coarse_change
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
            overlay = supported[labels] & cv2.dilate(ink.astype('uint8'), np.ones((9, 9), np.uint8)).astype(bool)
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
    remaining = ~border & ~overlay
    if valid is not None:
        remaining &= valid
    measured = (similarity + coarse_similarity) / 2 if toned else similarity
    score = float(measured[remaining].mean()) if remaining.any() else 0.
    visible = ~border & ~lost
    if valid is not None:
        visible &= valid
    # Flat ink is a tentative overlay: a moving face can expose a similarly
    # flat patch. Let returning tracks around residuals test that hypothesis.
    if unresolved:
        nearby = cv2.dilate(unexplained.astype('uint8'), np.ones((21, 21), np.uint8)).astype(bool)
        motion_region = nearby & interior
        if (moving_subject(gray_a, gray_b, motion_region, visible)
                or moving_subject(gray_b, gray_a, motion_region, visible)):
            return Match(['burst', *transforms, *edits], score, rects)
    if lost.any():
        # Require directly matching texture outside regions whose detail is lost.
        texture = (cv2.dilate(gray_b, None) - cv2.erode(gray_b, None)) > 12
        clear = remaining & ~cv2.dilate(lost.astype('uint8'), np.ones((9, 9), np.uint8)).astype(bool)
        if (clear & texture).sum() < max(32, .20 * (remaining & texture).sum()) or clear.sum() < .35 * remaining.sum():
            return Match(['uncertain', *transforms, *edits], score, rects)
    if valid is not None and score >= .82 and not unresolved:
        return Match([*(transforms or ['whole']), *edits], score, rects)
    fraction = remaining.sum() / valid.sum() if valid is not None else remaining.mean()
    if not unresolved and (edits or resampled_crop) and score >= .91 and fraction >= .65 and gray_b[remaining].std() > 12:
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
        whole_result, _ = compare(left, right, whole, ['whole'])
        if 'uncertain' not in whole_result.tags:
            return whole_result
        if rects != whole:
            padded, _ = compare(left, right, rects, ['padding'])
            if 'uncertain' not in padded.tags:
                return padded
        # A large blur can remove the SIFT correspondences. Check the
        # identity alignment only if coarse structure agrees across the frame.
        views = [crop(image, rect) for image, rect in zip((left, right), rects)]
        ratios = [im.shape[1] / im.shape[0] for im in views]
        if abs(ratios[0] / ratios[1] - 1) < .02:
            coarse = [cv2.cvtColor(cv2.resize(im, (32, 32), interpolation=cv2.INTER_AREA),
                                   cv2.COLOR_RGB2GRAY) for im in views]
            if min(im.std() for im in coarse) > 12 and ssim_map(*coarse).mean() >= .88:
                candidate = edited_match(left, right, rects, ['padding'] if rects != whole else [])
                if 'blur' in candidate.tags:
                    return candidate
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
    strict, resampled_crop = compare(left, right, aligned, transforms or ['whole'])
    if 'uncertain' in strict.tags:
        valid = None
        if 'crop' in transforms and 'padding' in transforms:
            # JPEG ringing can leave a narrow fringe just inside the detected border.
            width, height = comparison_size(crop(left, aligned[0]), crop(right, aligned[1]))
            if min(width, height) >= 32:
                valid = np.zeros((height, width), bool)
                valid[8:-8, 8:-8] = True
        strict = edited_match(left, right, aligned, transforms, valid, resampled_crop=resampled_crop)
    strict.matrix = rect_matrix(aligned)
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


def similarity_match(a, b, rects, matrix, *, valid=None):
    """Score the shared pixels without classifying edits or motion."""
    gray_a, gray_b = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in (a, b)]
    similarity = ssim_map(gray_a, gray_b)
    if valid is not None:
        score = similarity[valid].mean()
    else:
        score = similarity.mean()
        if min(gray_a.shape) >= 3 and distributed_mismatch(gray_a, gray_b, similarity):
            return None
    return Match([], float(np.clip(score, -1, 1)), rects, matrix)


def axis_similarity(left, right, rects, *, direct=False):
    crops = [crop(im, rect) for im, rect in zip((left, right), rects)]
    size = comparison_size(*crops)
    a, b = [cv2.resize(im, size, interpolation=cv2.INTER_AREA) for im in crops]
    if direct:
        # Without a feature fit, require the same pixel agreement as a whole-frame match.
        score, local_difference, _ = pixel_score(a, b)
        if score < .82 or local_difference:
            return None
        return Match([], score, rects, rect_matrix(rects))
    return similarity_match(a, b, rects, rect_matrix(rects))


def oriented_match(left, right, first, second, matrix, source, flip, rotation, *, similarity_only=False):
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
    if similarity_only:
        return similarity_match(a, b, rects, matrix.T.ravel().tolist(), valid=valid)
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
    # Rotating a block grid away from its native axes can obscure its phase.
    # Reuse the inverse fit when the first comparison leaves residuals.
    if 'uncertain' in result.tags and min(abs(linear[0])) > .002 * scale:
        reverse = aligned_previews(right, left, rects[::-1], inverse, 1 / scale, source_overlap)
        if reverse is not None:
            warped, native, valid = reverse
            alternative = edited_match(warped, native, (bounds(warped), bounds(native)), tags, valid)
            if 'blur' in alternative.tags and 'uncertain' not in alternative.tags:
                result = alternative
    result.matrix = matrix.T.ravel().tolist()
    result.rects = rects
    return result


def verify(left, right, first, second, *, similarity_only=False):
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
                if similarity_only:
                    rects = intersect_content(aligned, (first.rect, second.rect))
                    match = axis_similarity(left, right, rects)
                    if match:
                        results.append(match)
                else:
                    results.append(axis_match(left, right, first, second, aligned))
                continue
            if first.rect == bounds(left) and second.rect == bounds(right):
                continue
        if flip:
            matrix[:, 2] += matrix[:, 0] * left.shape[1]
            matrix[:, 0] *= -1
        match = oriented_match(left, right, first, second, matrix, source, flip, rotation,
                               similarity_only=similarity_only)
        if match:
            results.append(match)
    if results:
        return max(results, key=lambda r: r.score)
    if similarity_only:
        whole = (bounds(left), bounds(right))
        rects = (first.rect, second.rect)
        result = axis_similarity(left, right, whole, direct=True)
        if rects != whole and result is None:
            result = axis_similarity(left, right, rects, direct=True)
        return result
    result = axis_match(left, right, first, second, None)
    if result.rects:
        result.matrix = rect_matrix(result.rects)
    return result
