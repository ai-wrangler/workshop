"""Photo analysis with a vision model on OpenRouter.

1. First look: the whole photo (downscaled to 2048 px) -> every different item, a counting strategy, a number
   or range, one or two lines of reasoning, regions and per-object points.
2. Second look: crops cut from the full-size original for items with many parts, labels or uncertain names,
   because models shrink large photos and lose small details.
3. OpenCV count (counting.py) for many similar parts on a plain background. If the counts differ, both are shown.
The model is a setting. Costs are recorded per call.
"""
import base64
import json
import logging
import re
import time
from decimal import Decimal

import httpx

from . import config, costs, counting, db, photos

log = logging.getLogger("uvicorn.error")
API = "https://openrouter.ai/api/v1/chat/completions"
CATEGORY_LIST = ", ".join(config.CATEGORIES)
MAX_SECOND_LOOKS = 4


class VisionError(RuntimeError):
    pass


FIRST_LOOK = f"""You are the stock-taking assistant for a private electronics and DIY workshop (Raspberry Pi and ESP32
projects, sensors, displays, power, 3D printing, antennas, tools and machines). Look at ONE photo, list every
DIFFERENT kind of item in it, and reason out how many there are. Answer with JSON only.

Rules
- One entry per different item type; identical items are one entry with a count.
- Pick a counting strategy for each entry:
  * "individual": few (up to about 30) clearly separate objects. Count them one by one and give one point per
    counted object.
  * "label": the quantity is printed on a bag, reel, tube or box. Use it, copy the printed text to label_text and
    set ask_pack_opened=true unless the pack is clearly sealed.
  * "estimate": many small or overlapping parts. Give your best number with a low-high range. Set
    suggest_spread_out=true (a new photo with the parts spread on plain paper would count better) and/or
    suggest_weigh=true (weigh 10, then all of them).
  * "consumable": filament, solder, glue, tape, wire on a spool. Estimate what is left in g, ml or m with a range,
    and say whether weighing (total minus the empty spool) would be better.
  * "hidden": stacked, inside a closed box, or partly out of frame. Count only what is visible and say in
    hidden_note what cannot be seen.
  * "lot": a container of mixed small things not worth sorting (e.g. a jar of mixed screws). One entry with kind
    "lot", a contents list and a rough quantity.
- reasoning: one or two short sentences: how you recognised it and how you got the number.
- NEVER invent part numbers, ratings or values. part_number only when it is legibly printed (copy it exactly).
  Every spec has a source: "read" (printed on the part), "label" (printed on the bag or box) or
  "general_knowledge" (what such a part usually has; you did not read it). Leave a spec out rather than guess.
- identification: "sure", "likely" or "unsure". When not sure, better_photo says exactly which photo would settle
  it (for example "close-up of the chip markings" or "the back of the board").
- name in English, specific but short (e.g. "ESP32-WROOM-32 DevKit board", "M3x8 socket head screw").
  name_lv: the Latvian name if you know it reliably, otherwise "".
- category: one of {CATEGORY_LIST}. unit: pcs, m, g or ml.
- box: the region containing all objects of that entry, {{"x0":..,"y0":..,"x1":..,"y1":..}} in 0-1000 of the image
  width and height, origin top-left.
- points: for "individual", one {{"x":..,"y":..}} (0-1000) at the centre of each counted object, at most 60.
- plain_background: true if the objects lie on a plain, even background without touching each other much.
- For tools and machines add capabilities you can see or read (build size, nozzle, ranges); mark the source.
- Multiple photos (Photo 1 of N, Photo 2 of N, ...): when more than one photo is supplied, they show DIFFERENT
  VIEWS OF THE SAME ITEM, PACK, OR ASSORTMENT BOX (e.g. front label + back/open compartments or chip close-up).
  Combine evidence across all photos into ONE unified analysis without double-counting across views. For an
  assortment box showing label + visible compartments, keep it as ONE entry (kind "lot" or "part" with the label
  count or estimated total) and list the visible compartments/sizes in contents and specs rather than splitting
  each compartment into separate items, unless the owner's note asks to split them. Set photo_index (1..N) to the
  photo that box and points refer to.

JSON shape:
{{"items":[{{"name":"","name_lv":"","other_names":[],"category":"","kind":"part|lot|tool|machine|supply",
"strategy":"individual|label|estimate|consumable|hidden|lot","quantity":0,"low":null,"high":null,"unit":"pcs",
"label_text":"","ask_pack_opened":false,"reasoning":"","identification":"sure|likely|unsure","better_photo":"",
"hidden_note":"","part_number":"","manufacturer":"","specs":[{{"key":"","value":"","source":""}}],
"capabilities":[],"contents":"","condition":"new|good|used|worn|broken","photo_index":1,
"box":{{"x0":0,"y0":0,"x1":1000,"y1":1000}},"points":[],"plain_background":false,"suggest_spread_out":false,
"suggest_weigh":false}}],"photo_quality":"good|blurry|dark|too_far","photo_notes":""}}"""

SECOND_LOOK = """This is a full-resolution crop from a workshop photo. It should show: {name}.
The first look at the whole (downscaled) photo said: {quantity} {unit} (range {low}-{high}), strategy {strategy}.
Reasoning then: {reasoning}

Look again at this crop only:
- If the objects can be counted, count them one by one, scanning row by row, and give one point per object
  ({{"x":..,"y":..}} in 0-1000 of THIS crop, at most 80). If they cannot all be seen, say so.
- Read any printed text: part numbers, values, quantities on labels. Never guess text you cannot read.
- Correct the name if the close-up shows it is something else.
Answer with JSON only:
{{"count":0,"low":null,"high":null,"points":[],"label_text":"","part_number":"","name":"",
"specs":[{{"key":"","value":"","source":"read|label|general_knowledge"}}],"identification":"sure|likely|unsure",
"reasoning":"one or two sentences"}}"""


def _parse_json(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise VisionError("The model did not answer with JSON.")


_price_cache = {}


def _price(model):
    """USD per token (prompt, completion) from OpenRouter's public model list, for when usage.cost is missing."""
    if not _price_cache:
        try:
            for m in httpx.get("https://openrouter.ai/api/v1/models", timeout=20).json()["data"]:
                _price_cache[m["id"]] = (float(m["pricing"]["prompt"]), float(m["pricing"]["completion"]))
        except Exception:
            pass
    return _price_cache.get(model, (0.0, 0.0))


def call_model(model, system, text, image_jpeg, job_id=None, purpose="analyse", max_tokens=16384):
    """One chat call with one or more images. Returns (parsed JSON, cost in EUR)."""
    if not config.OPENROUTER_API_KEY:
        raise VisionError("No OpenRouter key is set on the server. See the guide: deploy/set-secret.sh OPENROUTER_API_KEY")
    if isinstance(image_jpeg, (list, tuple)) and len(image_jpeg) > 1:
        user_content = [{"type": "text", "text": text}]
        for idx, jpg in enumerate(image_jpeg, 1):
            user_content.append({"type": "text", "text": f"Photo {idx} of {len(image_jpeg)}:"})
            user_content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpg).decode()}})
    else:
        single = image_jpeg[0] if isinstance(image_jpeg, (list, tuple)) else image_jpeg
        user_content = [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(single).decode()}},
        ]
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "usage": {"include": True},
    }
    headers = {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}", "HTTP-Referer": config.PUBLIC_URL,
               "X-Title": "Workshop"}
    last_error = None
    for attempt in range(3):
        try:
            r = httpx.post(API, json=body, headers=headers, timeout=180)
            if r.status_code == 400 and "response_format" in r.text and "response_format" in body:
                body.pop("response_format")          # some models refuse json mode; the prompt still asks for JSON
                continue
            if r.status_code == 400 and "max_tokens" in r.text and body.get("max_tokens", 0) > 4096:
                body["max_tokens"] = 4096
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last_error = f"OpenRouter answered {r.status_code}"
                time.sleep(4 * (attempt + 1))
                continue
            if r.status_code != 200:
                raise VisionError(f"OpenRouter answered {r.status_code}: {r.text[:300]}")
            data = r.json()
            if "error" in data:
                raise VisionError(f"OpenRouter error: {str(data['error'])[:300]}")
            usage = data.get("usage") or {}
            cost = usage.get("cost")
            if cost is None:
                p_in, p_out = _price(model)
                cost = usage.get("prompt_tokens", 0) * p_in + usage.get("completion_tokens", 0) * p_out
            eur = costs.record(job_id, purpose, model, usage.get("prompt_tokens"), usage.get("completion_tokens"), cost)
            content = data["choices"][0]["message"].get("content") or ""
            return _parse_json(content), eur
        except httpx.HTTPError as e:
            last_error = str(e)
            time.sleep(4 * (attempt + 1))
    raise VisionError(last_error or "OpenRouter did not answer.")


def _box_list(box):
    vals = None
    if isinstance(box, dict):
        try:
            vals = [float(box["x0"]), float(box["y0"]), float(box["x1"]), float(box["y1"])]
        except (KeyError, TypeError, ValueError):
            return None
    elif isinstance(box, list) and len(box) == 4:
        try:
            vals = [float(v) for v in box]
        except (TypeError, ValueError):
            return None
    if not vals:
        return None
    x0, x1 = sorted((max(0.0, min(1000.0, vals[0])), max(0.0, min(1000.0, vals[2]))))
    y0, y1 = sorted((max(0.0, min(1000.0, vals[1])), max(0.0, min(1000.0, vals[3]))))
    return [x0, y0, x1, y1]


def _spec_list(raw):
    out = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not k or v in (None, "", []):
                continue
            if isinstance(v, dict):
                val, src = v.get("value"), v.get("source") or "general_knowledge"
            else:
                val, src = v, "general_knowledge"
            if val not in (None, "", []):
                out.append({"key": str(k), "value": str(val), "source": src})
    elif isinstance(raw, list):
        for s in raw:
            if isinstance(s, dict) and s.get("key") and s.get("value") not in (None, "", []):
                out.append({"key": str(s["key"]), "value": str(s["value"]),
                            "source": s.get("source") or "general_knowledge"})
    return out


def _points(raw, limit=80):
    out = []
    for p in raw or []:
        try:
            x, y = (p["x"], p["y"]) if isinstance(p, dict) else (p[0], p[1])
            out.append([max(0.0, min(1000.0, float(x))), max(0.0, min(1000.0, float(y)))])
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return out[:limit]


def _num(v):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def needs_second_look(it):
    q = _num(it.get("quantity")) or 0
    return (it.get("strategy") in ("individual", "estimate", "hidden") and q >= 8) \
        or it.get("strategy") == "label" \
        or (it.get("identification") != "sure" and it.get("kind") != "lot")


def analyse(photo_or_photos, model, job_id=None, note="", second_look=True, opencv=True, purpose="analyse"):
    """Full analysis of one or more photos of the same item/box. Returns the structured result stored on the job."""
    started = time.time()
    photo_list = photo_or_photos if isinstance(photo_or_photos, list) else [photo_or_photos]
    imgs = [photos.load_rgb(p) for p in photo_list]
    max_side = 1600 if len(imgs) >= 4 else 2048
    first_jpegs = [photos.jpeg_bytes(im, max_side=max_side) for im in imgs]
    if len(imgs) == 1:
        user_text = "Analyse this photo." + (f" The owner says: {note}" if note else "")
        first_payload = first_jpegs[0]
    else:
        user_text = (
            f"Analyse these {len(imgs)} photos together. They are different views of the SAME item, pack, or "
            f"assortment box (for example front label + back or open compartments). Combine them without "
            f"double-counting, and for an assortment box keep it as one entry with a contents list unless asked otherwise."
            + (f" The owner says: {note}" if note else "")
        )
        first_payload = first_jpegs
    first_purpose = "test" if purpose == "test" else "analyse"
    second_purpose = "test" if purpose == "test" else "second_look"
    first, first_eur = call_model(model, FIRST_LOOK, user_text, first_payload, job_id, first_purpose)
    total_eur = Decimal(str(first_eur or 0))
    items = first.get("items") or []
    result = {"model": model, "photo_quality": first.get("photo_quality"), "photo_notes": first.get("photo_notes"),
              "photo_count": len(imgs), "items": []}
    looks = 0
    for it in items:
        it = dict(it)
        it["specs"] = _spec_list(it.get("specs"))
        it["capabilities"] = _spec_list(it.get("capabilities"))
        try:
            p_idx = int(it.get("photo_index") or 1)
        except (TypeError, ValueError):
            p_idx = 1
        p_idx = max(1, min(len(imgs), p_idx))
        it["photo_index"] = p_idx
        target_img = imgs[p_idx - 1]
        box = _box_list(it.get("box"))
        it["box"] = box
        it["points"] = _points(it.get("points"), 60)
        q1 = _num(it.get("quantity"))
        it["counts"] = {"first_look": q1}
        if len(it["points"]) and it.get("strategy") == "individual":
            it["counts"]["points_marked"] = len(it["points"])
        if second_look and box and looks < MAX_SECOND_LOOKS and needs_second_look(it):
            region, px_box = photos.crop(target_img, box)
            if region is not None:
                looks += 1
                try:
                    prompt = SECOND_LOOK.format(name=it.get("name"), quantity=it.get("quantity"), unit=it.get("unit"),
                                                low=it.get("low"), high=it.get("high"), strategy=it.get("strategy"),
                                                reasoning=it.get("reasoning"))
                    second, second_eur = call_model(model, "You check details in close-up photos. JSON only.", prompt,
                                                    photos.jpeg_bytes(region, max_side=2048), job_id, second_purpose, 12288)
                    total_eur += Decimal(str(second_eur or 0))
                    _merge_second_look(it, second, px_box, target_img.size)
                except VisionError as e:
                    it["second_look_error"] = str(e)
        if opencv and box and it.get("plain_background") and it.get("strategy") in ("individual", "estimate") \
                and (it["counts"].get("second_look") or q1 or 0) >= 4:
            region, px_box = photos.crop(target_img, box, pad=0.02)
            if region is not None:
                cv = counting.count_blobs(region)
                if cv:
                    it["counts"]["opencv"] = cv["count"]
                    it["opencv"] = {**cv, "centres": _map_points(cv["centres"], px_box, target_img.size)}
        _reconcile(it)
        result["items"].append(it)
    result["seconds"] = round(time.time() - started, 1)
    result["second_looks"] = looks
    result["cost_eur"] = float(round(total_eur, 5))
    return result


def _map_points(points, px_box, size):
    """Points in 0-1000 of a crop -> 0-1000 of the full image."""
    w, h = size
    x0, y0, x1, y1 = px_box
    return [[round((x0 + px / 1000 * (x1 - x0)) / w * 1000, 1), round((y0 + py / 1000 * (y1 - y0)) / h * 1000, 1)]
            for px, py in points]


def _merge_second_look(it, second, px_box, size):
    count = _num(second.get("count"))
    it["counts"]["second_look"] = count
    pts = _points(second.get("points"), 80)
    if pts:
        it["second_look_points"] = _map_points(pts, px_box, size)
    for key in ("label_text", "part_number"):
        if second.get(key) and not it.get(key):
            it[key] = second[key]
    if second.get("name") and second.get("identification") == "sure" and it.get("identification") != "sure":
        it["first_look_name"] = it.get("name")
        it["name"] = second["name"]
        it["identification"] = "sure"
    it["specs"] = _spec_list(it.get("specs"))
    seen = {(s.get("key") or "").lower() for s in it["specs"]}
    for s in _spec_list(second.get("specs")):
        if (s.get("key") or "").lower() not in seen:
            it["specs"].append(s)
            seen.add((s.get("key") or "").lower())
    if second.get("reasoning"):
        it["second_look_reasoning"] = second["reasoning"]
    if count is not None:
        if second.get("low") is not None:
            it["second_low"], it["second_high"] = _num(second.get("low")), _num(second.get("high"))


def _reconcile(it):
    """Chooses the proposed number and says plainly when counts disagree."""
    c = it["counts"]
    first, second, cv = c.get("first_look"), c.get("second_look"), c.get("opencv")
    strategy = it.get("strategy")
    chosen = first
    if strategy in ("individual", "estimate", "hidden") and second is not None:
        chosen = second                                     # the full-resolution look is more reliable
        if it.get("second_low") is not None:
            it["low"], it["high"] = it["second_low"], it["second_high"]
        if it.get("second_look_points"):
            it["points"] = it["second_look_points"]
    values = [v for v in (first, second, cv) if v is not None]
    if len(values) >= 2:
        lo, hi = min(values), max(values)
        if hi - lo > max(1, 0.1 * hi):
            it["counts_disagree"] = True
            parts = [f"first look {first:g}" if first is not None else "",
                     f"close-up {second:g}" if second is not None else "",
                     f"image segmentation {cv:g}" if cv is not None else ""]
            it["disagreement"] = "Counts differ: " + ", ".join(p for p in parts if p) + ". Please check."
            it["low"] = min(lo, _num(it.get("low")) or lo)
            it["high"] = max(hi, _num(it.get("high")) or hi)
            if strategy == "individual":
                it["strategy_after_check"] = "estimate"
    it["quantity"] = chosen if chosen is not None else 0
