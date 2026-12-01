"""Image-space geometry. Every matrix maps source preview pixels to OCR pixels."""

import cv2
import numpy as np

VERSION = "quad-deskew-clean-v1"


def page_quad(gray):
    height, width = gray.shape
    scale = min(1, 850 / max(width, height))
    small = cv2.resize(gray, None, fx=scale, fy=scale) if scale < 1 else gray
    smooth = cv2.GaussianBlur(small, (5, 5), 0)
    edges = cv2.Canny(smooth, 35, 100)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
        portion = cv2.contourArea(contour) / small.size
        if not 0.30 <= portion <= 0.95:
            continue
        poly = cv2.approxPolyDP(contour, 0.022 * cv2.arcLength(contour, True), True)
        if len(poly) != 4 or not cv2.isContourConvex(poly):
            continue
        points = poly.reshape(4, 2).astype(np.float32) / scale
        scores, deltas = points.sum(axis=1), points[:, 0] - points[:, 1]
        order = [scores.argmin(), deltas.argmax(), scores.argmax(), deltas.argmin()]
        if len(set(order)) == 4:
            return points[order]
    return None


def rectify(gray):
    quad = page_quad(gray)
    if quad is None:
        return gray, np.eye(3), False
    ul, ur, lr, ll = quad
    width = round(max(np.linalg.norm(ur - ul), np.linalg.norm(lr - ll)))
    height = round(max(np.linalg.norm(ll - ul), np.linalg.norm(lr - ur)))
    if min(width, height) < 64 or max(width, height) > 2500 or width * height > 4_000_000:
        return gray, np.eye(3), False
    # A white margin avoids deleting glyphs at the page edge during OCR.
    margin = 12
    target = np.array(
        [[margin, margin], [width + margin, margin],
         [width + margin, height + margin], [margin, height + margin]],
        dtype=np.float32,
    )
    transform = cv2.getPerspectiveTransform(quad.astype(np.float32), target)
    warped = cv2.warpPerspective(gray, transform, (width + 2 * margin, height + 2 * margin),
                                 borderValue=255)
    return warped, transform, True


def deskew(gray):
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    merged = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 26), np.uint8))
    lines = cv2.HoughLinesP(merged, 1, np.pi / 180, 45,
                            minLineLength=max(45, gray.shape[1] // 8), maxLineGap=12)
    angles = []
    if lines is not None:
        for x1, y1, x2, y2 in lines[:, 0]:
            angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
            if abs(angle) <= 9:
                angles.append(angle)
    angle = float(np.median(angles)) if len(angles) >= 5 else 0.0
    if abs(angle) < 0.8:
        return gray, np.eye(3), 0.0
    height, width = gray.shape
    rotation = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
    rotated = cv2.warpAffine(gray, rotation, (width, height), borderValue=255)
    return rotated, np.vstack((rotation, [0, 0, 1])), angle


def preprocess(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    warped, perspective, found = rectify(gray)
    aligned, rotation, angle = deskew(warped)
    background = cv2.GaussianBlur(aligned, (0, 0), 19)
    clean = cv2.divide(aligned, np.maximum(background, 1), scale=244)
    clean = cv2.addWeighted(clean, 1.4, cv2.GaussianBlur(clean, (0, 0), 1.0), -0.4, 0)
    return clean, rotation @ perspective, {"quadDetected": found, "deskewDegrees": round(angle, 2)}
