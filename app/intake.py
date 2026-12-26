"""Photo intake: jobs, the review list, and turning accepted proposals into stock.

Nothing goes into stock before I accept it on the review screen.
"""
import re
from datetime import date
from decimal import Decimal

from . import config, db, photos, specs as spec_lib, stock, voice
from .db import J
from .stock import StockError, num

LOC_HINT_RE = re.compile(r"\b([A-Za-z]{1,4}-S\d{1,3}(?:-B\d{1,4})?)\b")

METHOD_FOR_STRATEGY = {"individual": "counted", "label": "label", "estimate": "estimated", "consumable": "estimated",
                       "hidden": "estimated", "lot": "estimated"}
EDITABLE = {"name", "other_names", "category", "kind", "quantity", "low", "high", "unit", "method", "part_number",
            "manufacturer", "contents", "condition", "location_id", "new_location", "location_note", "pack_opened",
            "notes", "specs"}


def create_job(photo_id_or_ids, note="", voice_note_id=None):
    pids = list(dict.fromkeys(
        photo_id_or_ids if isinstance(photo_id_or_ids, (list, tuple)) else [photo_id_or_ids]
    ))
    if not pids:
        raise StockError("At least one photo is required.")
    note = (note or "").strip()
    vn_id = None
    if voice_note_id:
        vn = voice.get_voice_note(voice_note_id=voice_note_id)
        if vn:
            vn_id = vn["id"]
            if not note and vn["transcript"]:
                note = vn["transcript"]
    with db.tx() as cur:
        cur.execute(
            "INSERT INTO intake_jobs (photo_id, note, voice_note_id) VALUES (%s, %s, %s) RETURNING *",
            (pids[0], note[:500], vn_id),
        )
        job = cur.fetchone()
        for pos, pid in enumerate(pids):
            cur.execute(
                "INSERT INTO intake_job_photos (job_id, photo_id, position) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (job["id"], pid, pos),
            )
        return job


def job_photos(job_id):
    rows = db.all_(
        "SELECT p.*, jp.position FROM intake_job_photos jp JOIN photos p ON p.id = jp.photo_id "
        "WHERE jp.job_id = %s ORDER BY jp.position, jp.photo_id",
        (job_id,),
    )
    if rows:
        return rows
    return db.all_("SELECT p.*, 0 AS position FROM intake_jobs j JOIN photos p ON p.id = j.photo_id WHERE j.id = %s", (job_id,))


def add_photos_to_job(job_id, photo_ids, reanalyse=True):
    existing = job_photos(job_id)
    if not existing:
        raise StockError("No such photo job.")
    if len(existing) + len(photo_ids) > 8:
        raise StockError("At most 8 photos can be grouped into one item.")
    start_pos = max((p["position"] for p in existing), default=-1) + 1
    with db.tx() as cur:
        for i, pid in enumerate(photo_ids):
            cur.execute(
                "INSERT INTO intake_job_photos (job_id, photo_id, position) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (job_id, pid, start_pos + i),
            )
    if reanalyse:
        with db.tx() as cur:
            cur.execute("DELETE FROM intake_candidates WHERE job_id = %s AND decision = 'pending'", (job_id,))
            cur.execute("UPDATE intake_jobs SET status = 'queued', error = '' WHERE id = %s", (job_id,))


def candidate_from_ai(it, default_location_id=None):
    strategy = it.get("strategy") or "estimate"
    method = METHOD_FOR_STRATEGY.get(strategy, "estimated")
    if it.get("counts_disagree"):
        method = "estimated"
    names = [n for n in [it.get("name_lv"), *(it.get("other_names") or [])] if n]
    specs = spec_lib.clean_specs(it.get("specs"), default_source="general_knowledge")
    caps = spec_lib.clean_specs(it.get("capabilities"), default_source="general_knowledge")
    suggestions = []
    if it.get("suggest_spread_out"):
        suggestions.append("spread")
    if it.get("suggest_weigh") or strategy == "consumable":
        suggestions.append("weigh")
    unit = it.get("unit") if it.get("unit") in config.UNITS else "pcs"
    qty = it.get("quantity") or 0
    return {
        "name": (it.get("name") or "Unknown item")[:200], "other_names": names[:10],
        "category": it.get("category") if it.get("category") in config.CATEGORIES else "other",
        "kind": it.get("kind") if it.get("kind") in config.KINDS else ("lot" if strategy == "lot" else "part"),
        "strategy": strategy, "method": method, "quantity": round(float(qty), 2) if unit != "pcs" else int(round(float(qty))),
        "low": it.get("low"), "high": it.get("high"), "unit": unit,
        "reasoning": it.get("reasoning") or "", "second_look_reasoning": it.get("second_look_reasoning") or "",
        "identification": it.get("identification") or "likely", "better_photo": it.get("better_photo") or "",
        "hidden_note": it.get("hidden_note") or "", "label_text": it.get("label_text") or "",
        "ask_pack_opened": bool(it.get("ask_pack_opened")), "pack_opened": None,
        "part_number": it.get("part_number") or "", "manufacturer": it.get("manufacturer") or "",
        "specs": specs, "capabilities": caps, "contents": it.get("contents") or "",
        "condition": it.get("condition") if it.get("condition") in config.CONDITIONS else "good",
        "box": it.get("box"), "photo_index": int(it.get("photo_index") or 1), "points": it.get("points") or [], "counts": it.get("counts") or {},
        "counts_disagree": bool(it.get("counts_disagree")), "disagreement": it.get("disagreement") or "",
        "opencv_centres": (it.get("opencv") or {}).get("centres") or [],
        "suggestions": suggestions, "location_id": default_location_id, "location_note": "", "notes": "",
        "first_look_name": it.get("first_look_name") or "",
    }


def _location_from_note(note):
    """Finds a shelf/box code like W-S2-B05 or an existing location code in the photo note."""
    if not note:
        return None, ""
    m = LOC_HINT_RE.search(note)
    if m:
        code = m.group(1).upper()
        loc = stock.get_location(code=code)
        return (loc["id"], "") if loc else (None, code)
    existing = {l["code"].upper(): l["id"] for l in stock.locations()}
    for tok in re.findall(r"[A-Za-z0-9-]+", note.upper()):
        if tok in existing:
            return existing[tok], ""
    return None, ""


def save_result(job_id, result, seconds):
    job = db.one("SELECT note FROM intake_jobs WHERE id = %s", (job_id,))
    note_loc_id, note_new_loc = _location_from_note(job["note"] if job else "")
    if note_loc_id:
        default_loc = note_loc_id
    elif note_new_loc:
        default_loc = None
    else:
        last_loc = db.one("SELECT data->>'location_id' AS l FROM intake_candidates WHERE decision = 'accepted' "
                          "AND data->>'location_id' IS NOT NULL ORDER BY decided_at DESC LIMIT 1")
        default_loc = int(last_loc["l"]) if last_loc and last_loc["l"] and last_loc["l"].isdigit() else None
    with db.tx() as cur:
        cur.execute("UPDATE intake_jobs SET status = 'ready', result = %s, model = %s, analysed_at = now(), seconds = %s, "
                    "error = '' WHERE id = %s", (J(result), result.get("model", ""), seconds, job_id))
        for pos, it in enumerate(result.get("items") or []):
            data = candidate_from_ai(it, default_loc)
            if note_new_loc:
                data["new_location"] = note_new_loc
            matches = stock.find_duplicates(data["name"], data["other_names"], data["part_number"], data["category"])
            cur.execute("INSERT INTO intake_candidates (job_id, position, data, matches, mode) VALUES (%s,%s,%s,%s,%s)",
                        (job_id, pos, J(data), J(matches), "" if matches else "new_item"))


def jobs(statuses=None, limit=200):
    sql = ("SELECT j.*, p.uid, p.width, p.height, vn.uid AS voice_uid, vn.duration_s AS voice_duration, "
           "GREATEST(1, (SELECT count(*) FROM intake_job_photos jp WHERE jp.job_id = j.id)) AS n_photos, "
           "(SELECT count(*) FROM intake_candidates c WHERE c.job_id = j.id) AS n_items, "
           "(SELECT count(*) FROM intake_candidates c WHERE c.job_id = j.id AND c.decision = 'pending') AS n_pending "
           "FROM intake_jobs j JOIN photos p ON p.id = j.photo_id LEFT JOIN voice_notes vn ON vn.id = j.voice_note_id ")
    if statuses:
        return db.all_(sql + "WHERE j.status = ANY(%s) ORDER BY j.id DESC LIMIT %s", (list(statuses), limit))
    return db.all_(sql + "ORDER BY j.id DESC LIMIT %s", (limit,))


def get_job(job_id):
    job = db.one("SELECT j.*, p.uid, p.width, p.height, p.id AS photo_id, "
                 "vn.uid AS voice_uid, vn.duration_s AS voice_duration "
                 "FROM intake_jobs j JOIN photos p ON p.id = j.photo_id "
                 "LEFT JOIN voice_notes vn ON vn.id = j.voice_note_id "
                 "WHERE j.id = %s", (job_id,))
    if job:
        job["photos"] = job_photos(job_id)
        job["candidates"] = db.all_("SELECT * FROM intake_candidates WHERE job_id = %s ORDER BY position, id", (job_id,))
    return job


def set_job_note(job_id, note, voice_note_id=None, reanalyse=False):
    vn_id = None
    if voice_note_id:
        vn = voice.get_voice_note(voice_note_id=voice_note_id)
        if vn:
            vn_id = vn["id"]
            if not note and vn["transcript"]:
                note = vn["transcript"]
    with db.tx() as cur:
        cur.execute(
            "UPDATE intake_jobs SET note = %s, voice_note_id = COALESCE(%s, voice_note_id) WHERE id = %s",
            ((note or "")[:500], vn_id, job_id),
        )
    if reanalyse:
        retry_job(job_id)


def get_candidate(cid):
    return db.one("SELECT * FROM intake_candidates WHERE id = %s", (cid,))


def update_candidate(cid, changes):
    c = get_candidate(cid)
    if not c or c["decision"] != "pending":
        raise StockError("This proposal is already decided.")
    data = dict(c["data"])
    for k, v in changes.items():
        if k in EDITABLE:
            data[k] = v
    if "pack_opened" in changes and changes["pack_opened"] is True and data.get("method") == "label":
        data["method"] = "estimated"
        data["high"] = data.get("quantity")
        data["notes"] = (data.get("notes") or "") + " Pack was opened; the label number is an upper limit."
    if "pack_opened" in changes and changes["pack_opened"] is False and data.get("strategy") == "label":
        data["method"] = "label"
    mode = changes.get("mode", c["mode"])
    target = changes.get("target_item_id", c["target_item_id"])
    if mode not in ("", "new_item", "add_stock", "recount"):
        raise StockError("Unknown choice.")
    with db.tx() as cur:
        cur.execute("UPDATE intake_candidates SET data = %s, mode = %s, target_item_id = %s WHERE id = %s",
                    (J(data), mode, target, cid))
    return get_candidate(cid)


def refresh_matches(cid):
    c = get_candidate(cid)
    d = c["data"]
    matches = stock.find_duplicates(d["name"], d.get("other_names") or [], d.get("part_number", ""), d.get("category", ""))
    with db.tx() as cur:
        cur.execute("UPDATE intake_candidates SET matches = %s WHERE id = %s", (J(matches), cid))
    return matches


def split_candidate(cid, quantity):
    c = get_candidate(cid)
    if not c or c["decision"] != "pending":
        raise StockError("This proposal is already decided.")
    data = dict(c["data"])
    q = Decimal(str(data.get("quantity") or 0))
    part = Decimal(str(quantity))
    if part <= 0 or part >= q:
        raise StockError(f"Split off between 0 and {num(q)}.")
    new = {**data, "quantity": num(part), "name": data["name"] + " (part 2)", "points": [], "low": None, "high": None}
    data["quantity"] = num(q - part)
    data["low"], data["high"] = None, None
    with db.tx() as cur:
        cur.execute("UPDATE intake_candidates SET data = %s WHERE id = %s", (J(data), cid))
        cur.execute("INSERT INTO intake_candidates (job_id, position, data, matches, mode) VALUES (%s,%s,%s,%s,'new_item') RETURNING id",
                    (c["job_id"], c["position"], J(new), J([])))
        return cur.fetchone()["id"]


def merge_candidates(keep_id, other_id):
    a, b = get_candidate(keep_id), get_candidate(other_id)
    if not a or not b or a["job_id"] != b["job_id"] or a["decision"] != "pending" or b["decision"] != "pending":
        raise StockError("Only two open proposals from the same photo can be merged.")
    if a["data"].get("unit") != b["data"].get("unit"):
        raise StockError("These two are counted in different units.")
    data = dict(a["data"])
    data["quantity"] = num(Decimal(str(data.get("quantity") or 0)) + Decimal(str(b["data"].get("quantity") or 0)))
    for k in ("low", "high"):
        if data.get(k) is not None and b["data"].get(k) is not None:
            data[k] = num(Decimal(str(data[k])) + Decimal(str(b["data"][k])))
        else:
            data[k] = None
    data["points"] = (data.get("points") or []) + (b["data"].get("points") or [])
    data["other_names"] = list(dict.fromkeys((data.get("other_names") or []) + [b["data"]["name"]] + (b["data"].get("other_names") or [])))
    weaker = ["counted", "weighed", "label", "told", "estimated"]
    if b["data"].get("method") in weaker and data.get("method") in weaker:
        data["method"] = max(data["method"], b["data"]["method"], key=weaker.index)
    with db.tx() as cur:
        cur.execute("UPDATE intake_candidates SET data = %s WHERE id = %s", (J(data), keep_id))
        cur.execute("UPDATE intake_candidates SET decision = 'merged', decided_at = now() WHERE id = %s", (other_id,))
    _maybe_finish(a["job_id"])


def reject_candidate(cid):
    with db.tx() as cur:
        cur.execute("UPDATE intake_candidates SET decision = 'rejected', decided_at = now() WHERE id = %s AND decision = 'pending'", (cid,))
        row = cur.execute("SELECT job_id FROM intake_candidates WHERE id = %s", (cid,)).fetchone()
    if row:
        _maybe_finish(row["job_id"])


def accept_candidate(cid):
    """Puts one reviewed proposal into stock (new item, new stock for an existing item, or a recount)."""
    c = get_candidate(cid)
    if not c or c["decision"] != "pending":
        raise StockError("This proposal is already decided.")
    d = c["data"]
    job = db.one("SELECT * FROM intake_jobs WHERE id = %s", (c["job_id"],))
    mode = c["mode"] or ("new_item" if not c["matches"] else "")
    if not mode:
        raise StockError("Choose first: new stock for an existing item, a recount, or a separate item.")
    method = d.get("method") or "estimated"
    low, high = (d.get("low"), d.get("high")) if method == "estimated" else (None, None)
    location = d.get("new_location") or d.get("location_id") or None
    note = f"from photo #{job['id']}" + (f" ({d['label_text']})" if d.get("label_text") else "")
    actor = "photo"
    if mode == "new_item":
        fields = {
            "name": d["name"], "aliases": d.get("other_names") or [], "category": d.get("category"), "kind": d.get("kind"),
            "part_number": d.get("part_number", ""), "manufacturer": d.get("manufacturer", ""), "specs": d.get("specs") or {},
            "capabilities": d.get("capabilities") or {}, "contents": d.get("contents", ""), "condition": d.get("condition"),
            "unit": d.get("unit"), "quantity": d.get("quantity") or 0, "qty_method": method, "qty_low": low,
            "qty_high": high, "qty_note": note, "notes": d.get("notes", ""), "location_note": d.get("location_note", ""),
            "photo_missing": False,
        }
        if location:
            fields["location"] = location
        item_id = stock.create_item(fields, actor, summary=f"Added {d['name']}: {d.get('quantity')} {d.get('unit')} {note}, accepted by me")
    else:
        item_id = c["target_item_id"]
        if not item_id:
            raise StockError("Choose which existing item this is.")
        if mode == "add_stock":
            stock.change_quantity(item_id, "add", d.get("quantity") or 0, actor, method=method, note=note)
        else:
            stock.change_quantity(item_id, "set", d.get("quantity") or 0, actor, method=method, low=low, high=high, note=note)
        if location:
            loc_id, loc_note = stock.resolve_location(location, "me")
            if loc_id:
                stock.update_item(item_id, {"location_id": loc_id}, "me")
    jphotos = job_photos(job["id"])
    box_idx = int(d.get("photo_index") or 1)
    for idx, p in enumerate(jphotos, 1):
        photos.attach(item_id, p["id"], region=d.get("box") if idx == box_idx else None)
    with db.tx() as cur:
        cur.execute("UPDATE intake_candidates SET decision = 'accepted', decided_at = now(), result_item_id = %s, mode = %s "
                    "WHERE id = %s", (item_id, mode, cid))
    _maybe_finish(c["job_id"])
    return item_id


def _maybe_finish(job_id):
    with db.tx() as cur:
        open_ = cur.execute("SELECT count(*) AS n FROM intake_candidates WHERE job_id = %s AND decision = 'pending'", (job_id,)).fetchone()["n"]
        if open_ == 0:
            cur.execute("UPDATE intake_jobs SET status = 'done', reviewed_at = now() WHERE id = %s AND status = 'ready'", (job_id,))


def discard_job(job_id):
    with db.tx() as cur:
        cur.execute("UPDATE intake_candidates SET decision = 'rejected', decided_at = now() WHERE job_id = %s AND decision = 'pending'", (job_id,))
        cur.execute("UPDATE intake_jobs SET status = 'discarded', reviewed_at = now() WHERE id = %s", (job_id,))


def retry_job(job_id):
    with db.tx() as cur:
        cur.execute("DELETE FROM intake_candidates WHERE job_id = %s AND decision = 'pending'", (job_id,))
        cur.execute("UPDATE intake_jobs SET status = 'queued', error = '' WHERE id = %s AND status IN ('failed','paused_budget','ready')", (job_id,))


def add_manual_candidate(job_id):
    with db.tx() as cur:
        data = candidate_from_ai({"name": "New item", "quantity": 1, "strategy": "individual", "identification": "sure",
                                  "reasoning": "Added by me on the review screen."})
        cur.execute("INSERT INTO intake_candidates (job_id, position, data, matches, mode) VALUES (%s, 99, %s, '[]', 'new_item') RETURNING id",
                    (job_id, J(data)))
        cur.execute("UPDATE intake_jobs SET status = 'ready' WHERE id = %s AND status = 'done'", (job_id,))
        return cur.fetchone()["id"]
