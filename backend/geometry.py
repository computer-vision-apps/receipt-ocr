"""Image-space geometry: page quad detection, perspective warp, and safe text deskewing."""

from __future__ import annotations

import cv2
import numpy as np

VERSION = "quad-color-rectify-v2"


def order_quad(points):
    """Return 4 corners ordered [top-left, top-right, bottom-right, bottom-left] or None."""
    pts = np.asarray(points, dtype=np.float32)
    if pts.shape != (4, 2) or not np.all(np.isfinite(pts)):
        return None
    scores, deltas = pts.sum(axis=1), pts[:, 0] - pts[:, 1]
    order = [int(scores.argmin()), int(deltas.argmax()), int(scores.argmax()), int(deltas.argmin())]
    if len(set(order)) != 4:
        return None
    return pts[order]


def _approx_quad(contour):
    hull = cv2.convexHull(contour)
    peri = cv2.arcLength(hull, True)
    for frac in (0.014, 0.020, 0.028, 0.036):
        poly = cv2.approxPolyDP(hull, frac * peri, True)
        if len(poly) == 4 and cv2.isContourConvex(poly):
            return poly.reshape(4, 2).astype(np.float32)
    return None


def _edge_angle(a, b):
    return float(np.degrees(np.arctan2(float(b[1] - a[1]), float(b[0] - a[0]))))


def _sane_quad(pts, w, h):
    ordered = order_quad(pts)
    if ordered is None:
        return False
    ul, ur, lr, ll = ordered
    corners_at_edge = sum(1 for x, y in ordered if x <= 3 or x >= w - 4 or y <= 3 or y >= h - 4)
    if corners_at_edge >= 3:
        return False
    for idx in range(4):
        p0, p1, p2 = ordered[(idx - 1) % 4], ordered[idx], ordered[(idx + 1) % 4]
        v1, v2 = p0 - p1, p2 - p1
        n1, n2 = float(np.linalg.norm(v1)), float(np.linalg.norm(v2))
        if n1 < 0.14 * min(w, h) or n2 < 0.14 * min(w, h):
            return False
        deg = float(np.degrees(np.arccos(np.clip(float(np.dot(v1, v2) / (n1 * n2)), -1.0, 1.0))))
        if not 62.0 <= deg <= 118.0:
            return False
    top_ang, bot_ang = _edge_angle(ul, ur), _edge_angle(ll, lr)
    left_ang, right_ang = _edge_angle(ul, ll) - 90.0, _edge_angle(ur, lr) - 90.0
    if abs(top_ang - bot_ang) > 10.0 or abs(left_ang - right_ang) > 10.0:
        return False
    return max(abs(top_ang), abs(bot_ang), abs(left_ang), abs(right_ang)) <= 20.0


def _score_candidate(gray, grad_mag, pts):
    h, w = gray.shape
    mask_in = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask_in, [np.round(pts).astype(np.int32)], 255)
    ring = (cv2.dilate(mask_in, np.ones((23, 23), np.uint8)) > 0) & (mask_in == 0)
    if int(ring.sum()) < 400:
        return None
    ordered = order_quad(pts)
    if ordered is None:
        return None
    sides_with_exterior = 0
    edge_scores = []
    for idx in range(4):
        a, b = ordered[idx], ordered[(idx + 1) % 4]
        mid = 0.5 * (a + b)
        if 4 <= mid[0] <= w - 5 and 4 <= mid[1] <= h - 5:
            sides_with_exterior += 1
        edge_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.line(edge_mask, tuple(np.round(a).astype(int)), tuple(np.round(b).astype(int)), 255, thickness=5)
        vals = grad_mag[edge_mask > 0]
        if vals.size:
            edge_scores.append(float(np.mean(vals)))
    if sides_with_exterior < 3 or len(edge_scores) < 4:
        return None
    contrast = float(np.median(gray[mask_in > 0])) - float(np.median(gray[ring]))
    if contrast < 10.0:
        return None
    return min(edge_scores) * 0.5 + (sum(edge_scores) / 4.0) * 0.5 + min(contrast, 60.0) * 0.35


def page_quad(image):
    """Detect receipt page corners [UL, UR, LR, LL] on color or grayscale photos."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    height, width = gray.shape
    scale = min(1.0, 640.0 / max(width, height))
    small_gray = (
        cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1.0 else gray
    )
    sh, sw = small_gray.shape
    gx = cv2.Sobel(small_gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(small_gray, cv2.CV_32F, 0, 1, ksize=3)
    grad_mag = cv2.magnitude(gx, gy)

    candidates = []
    if image.ndim == 3:
        small_bgr = cv2.resize(image, (sw, sh), interpolation=cv2.INTER_AREA)
        lab = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        chroma = np.hypot(lab[:, :, 1] - 128.0, lab[:, :, 2] - 128.0)
        for weight in (0.7, 1.3):
            wh = np.clip(lab[:, :, 0] - weight * chroma, 0, 255).astype(np.uint8)
            closed_w = cv2.morphologyEx(wh, cv2.MORPH_CLOSE, np.ones((19, 19), np.uint8))
            _, otsu = cv2.threshold(cv2.GaussianBlur(closed_w, (5, 5), 0), 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
            otsu = cv2.morphologyEx(otsu, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
            padded = np.pad(otsu, 1, mode="constant", constant_values=0)
            contours, _ = cv2.findContours(padded, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for c in sorted(contours, key=cv2.contourArea, reverse=True)[:4]:
                candidates.append(c - 1)

    closed_g = cv2.morphologyEx(small_gray, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    bilat = cv2.bilateralFilter(closed_g, 9, 50, 50)
    for lo, hi in ((25, 80), (45, 130)):
        edges = cv2.morphologyEx(cv2.Canny(bilat, lo, hi), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        contours_e, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours_e, key=cv2.contourArea, reverse=True)[:5]:
            candidates.append(c)

    best, best_score = None, -1.0
    for c in candidates:
        c_area = cv2.contourArea(c)
        if not 0.14 <= c_area / float(sw * sh) <= 0.88:
            continue
        quad = _approx_quad(c)
        if quad is None:
            continue
        quad[:, 0] = np.clip(quad[:, 0], 0, sw - 1)
        quad[:, 1] = np.clip(quad[:, 1], 0, sh - 1)
        if not _sane_quad(quad, sw, sh):
            continue
        q_area = cv2.contourArea(quad)
        sol = min(c_area, q_area) / max(1.0, max(c_area, q_area))
        if sol < 0.90:
            continue
        sc = _score_candidate(small_gray, grad_mag, quad)
        if sc is None:
            continue
        total = sc * (0.6 + 0.4 * sol)
        if total > best_score:
            best_score, best = total, order_quad(quad / scale)
    return best


def _warp_quad(image, quad, *, margin=12):
    ul, ur, lr, ll = quad
    width = round(max(np.linalg.norm(ur - ul), np.linalg.norm(lr - ll)))
    height = round(max(np.linalg.norm(ll - ul), np.linalg.norm(lr - ur)))
    if min(width, height) < 48 or max(width, height) > 2500 or width * height > 4_000_000:
        return image, np.eye(3), False
    target = np.array(
        [[margin, margin], [width + margin, margin], [width + margin, height + margin], [margin, height + margin]],
        dtype=np.float32,
    )
    transform = cv2.getPerspectiveTransform(quad.astype(np.float32), target)
    border = (255, 255, 255) if image.ndim == 3 else 255
    warped = cv2.warpPerspective(image, transform, (width + 2 * margin, height + 2 * margin), borderValue=border)
    return warped, transform, True


def rectify(image):
    """Perspective-warp the detected page quad directly to a 12px margin."""
    quad = page_quad(image)
    if quad is None:
        return image, np.eye(3), False
    return _warp_quad(image, quad, margin=12)


def deskew(image):
    """Deskew tilted text using consensus Hough lines in the central page region."""
    height, width = image.shape[:2]
    y0, y1 = int(height * 0.10), max(int(height * 0.90), int(height * 0.10) + 16)
    x0, x1 = int(width * 0.10), max(int(width * 0.90), int(width * 0.10) + 16)
    crop = image[y0:y1, x0:x1] if height >= 64 and width >= 64 else image
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    merged = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 26), np.uint8))
    lines = cv2.HoughLinesP(merged, 1, np.pi / 180, 45, minLineLength=max(45, gray.shape[1] // 5), maxLineGap=10)
    angles = []
    if lines is not None:
        for x_1, y_1, x_2, y_2 in lines[:, 0]:
            angle = float(np.degrees(np.arctan2(y_2 - y_1, x_2 - x_1)))
            if abs(angle) <= 9.0:
                angles.append(angle)
    if len(angles) < 4:
        return image, np.eye(3), 0.0
    med = float(np.median(angles))
    mad = float(np.median([abs(a - med) for a in angles]))
    if mad > 1.2 or abs(med) < 1.5:
        return image, np.eye(3), 0.0
    rotation = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), med, 1.0)
    border = (255, 255, 255) if image.ndim == 3 else 255
    rotated = cv2.warpAffine(image, rotation, (width, height), borderValue=border)
    return rotated, np.vstack((rotation, [0.0, 0.0, 1.0])), med


def preprocess(image, *, corners=None):
    """Run color-preserving quad rectification and conservative text-line deskewing."""
    if corners is not None:
        raw_quad = order_quad(corners)
        source = "manual"
        pad_ratio = 1.0
    else:
        raw_quad = page_quad(image)
        source = "auto" if raw_quad is not None else "none"
        pad_ratio = 1.04

    warped, perspective, found, detected_coords = image, np.eye(3), False, None
    if raw_quad is not None:
        h_img, w_img = image.shape[:2]
        detected_coords = [[round(float(x), 1), round(float(y), 1)] for x, y in raw_quad]
        quad = raw_quad.copy()
        if pad_ratio != 1.0:
            center = quad.mean(axis=0)
            quad = center + (quad - center) * pad_ratio
        quad[:, 0] = np.clip(quad[:, 0], 0, w_img - 1)
        quad[:, 1] = np.clip(quad[:, 1], 0, h_img - 1)
        warped, perspective, found = _warp_quad(image, quad, margin=12)
        if not found:
            detected_coords, source = None, "none"

    aligned, rotation, angle = deskew(warped)
    return (
        aligned,
        rotation @ perspective,
        {
            "quadDetected": found,
            "quadSource": source,
            "quad": detected_coords,
            "deskewDegrees": round(angle, 2),
        },
    )
