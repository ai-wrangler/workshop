"""A second, ordinary count with image segmentation (OpenCV) for many similar parts on a plain background.

The background is estimated with a large median blur, so shadows and uneven light matter less. Blobs are
found on the difference image; touching parts are split by area (a blob twice the typical size counts as two).
"""
import cv2
import numpy as np


def count_blobs(pil_img, max_side=1600):
    img = np.array(pil_img.convert("RGB"))
    h, w = img.shape[:2]
    scale = min(1.0, max_side / max(h, w))
    if scale < 1:
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]
    if min(h, w) < 40:
        return None
    lab = cv2.cvtColor(img, cv2.COLOR_RGB2LAB)
    k = max(31, (min(h, w) // 6) | 1)
    k = min(k, 255 if k % 2 else 255)
    # difference from the local background in lightness and colour
    diff = np.zeros((h, w), np.float32)
    for ch in range(3):
        c = lab[:, :, ch]
        bg = cv2.medianBlur(c, k if k <= 255 else 255)
        diff += cv2.absdiff(c, bg).astype(np.float32) * (1.0 if ch == 0 else 1.5)
    diff = cv2.normalize(diff, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
    diff = cv2.GaussianBlur(diff, (5, 5), 0)
    _, mask = cv2.threshold(diff, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8), iterations=1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8), iterations=2)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    total = h * w
    blobs = [(cv2.contourArea(c), c) for c in contours]
    blobs = [(a, c) for a, c in blobs if total * 0.00015 < a < total * 0.3]
    if not blobs:
        return {"count": 0, "blobs": 0, "confidence": "low", "centres": []}
    areas = np.array([a for a, _ in blobs])
    typical = float(np.median(areas))
    count, centres = 0, []
    for a, c in blobs:
        if a < typical * 0.35:            # crumbs, reflections
            continue
        n = max(1, int(round(a / typical)))
        count += n
        m = cv2.moments(c)
        if m["m00"]:
            centres.append([round(m["m10"] / m["m00"] / w * 1000, 1), round(m["m01"] / m["m00"] / h * 1000, 1)])
    spread = float(np.std(areas) / typical) if typical else 9
    confidence = "high" if spread < 0.35 else "medium" if spread < 0.8 else "low"
    return {"count": count, "blobs": len(centres), "typical_area_px": round(typical), "confidence": confidence,
            "centres": centres[:300]}
