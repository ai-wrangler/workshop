"""Photo storage: HEIC/JPEG/PNG in, upright JPEG without GPS or other metadata out, plus cached smaller copies."""
import hashlib
import io
import secrets
from datetime import datetime

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from . import config, db

register_heif_opener()
Image.MAX_IMAGE_PIXELS = 80_000_000
MAX_UPLOAD_BYTES = 40 * 1024 * 1024
SIZES = {"thumb": 360, "medium": 1280, "large": 2048}


class PhotoError(ValueError):
    pass


def _taken_at(img):
    try:
        exif = img.getexif()
        raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)       # DateTimeOriginal / DateTime
        if raw:
            return datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S").replace(tzinfo=config.TZ)
    except Exception:
        pass
    return None


def save_upload(data: bytes, original_name=""):
    """Stores one photo. Returns the photos row. Converts HEIC, fixes rotation, drops all metadata (GPS too)."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise PhotoError("The photo is larger than 40 MB.")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise PhotoError("This file is not a photo I can read (JPEG, PNG, HEIC or WebP).")
    taken = _taken_at(img)
    icc = img.info.get("icc_profile")             # colour profile only; it carries no location
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    clean = img.copy()
    clean.info = {}
    out = io.BytesIO()
    clean.save(out, "JPEG", quality=92, optimize=True, **({"icc_profile": icc} if icc else {}))
    jpeg = out.getvalue()
    sha = hashlib.sha256(jpeg).hexdigest()
    uid = secrets.token_urlsafe(12).replace("-", "x").replace("_", "y")
    now = datetime.now(config.TZ)
    rel = f"{now:%Y/%m}/{uid}.jpg"
    path = config.PHOTO_DIR / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jpeg)
    with db.tx() as cur:
        cur.execute("INSERT INTO photos (uid, path, width, height, bytes, sha256, taken_at, original_name) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                    (uid, rel, clean.width, clean.height, len(jpeg), sha, taken, (original_name or "")[:200]))
        return cur.fetchone()


def get_photo(uid):
    return db.one("SELECT * FROM photos WHERE uid = %s", (uid,))


def original_path(photo):
    return config.PHOTO_DIR / photo["path"]


def variant_path(photo, size):
    """Smaller copy, made once and cached next to the original."""
    if size == "original":
        return original_path(photo)
    px = SIZES[size]
    src = original_path(photo)
    dst = src.with_name(f"{src.stem}.{size}.jpg")
    if not dst.exists():
        with Image.open(src) as img:
            img.thumbnail((px, px), Image.LANCZOS)
            img.save(dst, "JPEG", quality=85, optimize=True)
    return dst


def load_rgb(photo):
    img = Image.open(original_path(photo))
    return img.convert("RGB")


def jpeg_bytes(img, max_side=None, quality=88):
    if max_side and max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality)
    return out.getvalue()


def crop(img, region, pad=0.06):
    """Crop by a region in 0..1000 coordinates [x0, y0, x1, y1], with a little padding."""
    w, h = img.size
    x0, y0, x1, y1 = [max(0, min(1000, float(v))) for v in region]
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    px, py = (x1 - x0) * pad, (y1 - y0) * pad
    box = (int((x0 - px) / 1000 * w), int((y0 - py) / 1000 * h), int((x1 + px) / 1000 * w), int((y1 + py) / 1000 * h))
    box = (max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3]))
    if box[2] - box[0] < 16 or box[3] - box[1] < 16:
        return None, box
    return img.crop(box), box


def attach(item_id, photo_id, region=None, primary=None, cur=None):
    def _do(cur):
        has_primary = cur.execute("SELECT 1 FROM item_photos WHERE item_id = %s AND is_primary", (item_id,)).fetchone()
        is_primary = primary if primary is not None else not has_primary
        if is_primary:
            cur.execute("UPDATE item_photos SET is_primary = false WHERE item_id = %s", (item_id,))
        cur.execute("INSERT INTO item_photos (item_id, photo_id, region, is_primary) VALUES (%s,%s,%s,%s) "
                    "ON CONFLICT (item_id, photo_id) DO UPDATE SET region = COALESCE(EXCLUDED.region, item_photos.region), "
                    "is_primary = EXCLUDED.is_primary OR item_photos.is_primary",
                    (item_id, photo_id, db.J(region) if region else None, is_primary))
        cur.execute("UPDATE items SET photo_missing = false WHERE id = %s", (item_id,))
    if cur is not None:
        return _do(cur)
    with db.tx() as c:
        _do(c)
