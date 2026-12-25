"""Stock: items, quantities, free stock, locations, projects, history with undo, search and the build check.

Every write goes through this module, takes an `actor` ("me", "photo", "ai:Claude", ...) and writes history.
Nothing is ever deleted: items are archived, allocations are closed.
"""
import re
from datetime import date, datetime
from decimal import Decimal

from . import config, db, specs as spec_lib
from .db import J, jsonable, tx
from .text import build_search_text, fold, query_terms, words

HOLD_STATUSES = ("reserved", "built_in", "lent", "broken")   # listed, but not free
ITEM_FIELDS = {
    "name", "aliases", "category", "kind", "part_number", "manufacturer", "specs", "capabilities", "contents",
    "condition", "location_id", "location_note", "shop", "price", "price_note", "unit", "quantity", "qty_low",
    "qty_high", "qty_method", "qty_date", "qty_note", "tare_grams", "unit_weight_g", "notes", "photo_missing",
    "archived", "archived_reason",
}
JSON_FIELDS = {"specs", "capabilities"}


class StockError(ValueError):
    """A request that cannot be done; the message is shown to me or to the AI as is."""


# ---------- formatting ----------

def num(value):
    if value is None:
        return None
    value = Decimal(str(value))
    return int(value) if value == value.to_integral_value() else float(round(value, 3))


def location_label(loc):
    if not loc or not loc.get("code"):
        return ""
    parts = [p for p in (loc.get("room"), f"shelf {loc['shelf']}" if loc.get("shelf") else "",
                         f"box {loc['box']}" if loc.get("box") else "") if p]
    return f"{loc['code']} ({', '.join(parts)})" if parts else loc["code"]


def certainty(item, stale_days=None):
    """How sure the quantity is: level high / medium / low and a sentence."""
    stale_days = stale_days or db.get_setting("stale_days") or 365
    method = item.get("qty_method") or "told"
    when = item.get("qty_date")
    if isinstance(when, str):
        when = date.fromisoformat(when[:10])
    age = (date.today() - when).days if when else None
    how = config.QTY_METHODS.get(method, method)
    q, lo, hi, unit = num(item.get("quantity")), num(item.get("qty_low")), num(item.get("qty_high")), item.get("unit")
    text = f"{how} on {when.isoformat()}" if when else how
    if method == "estimated":
        level = "low"
        if lo is not None and hi is not None:
            text = f"estimated {q} ({lo}-{hi}) {unit} on {when.isoformat() if when else '?'}"
    elif method in ("counted", "weighed"):
        level = "high"
    else:
        level = "medium"
    if age is not None and age > stale_days:
        level = "low"
        text += f"; last checked {age} days ago"
    return {"level": level, "how": method, "date": when.isoformat() if when else None, "age_days": age, "text": text}


# ---------- history ----------

def record(cur, actor, entity, entity_id, action, summary, before=None, after=None, item_id=None, undo_of=None):
    cur.execute(
        "INSERT INTO history (actor, entity, entity_id, item_id, action, summary, before, after, undo_of) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (actor, entity, entity_id, item_id, action, summary,
         J(before) if before is not None else None, J(after) if after is not None else None, undo_of))
    return cur.fetchone()["id"]


def _diff(old, new):
    before, after = {}, {}
    for k, v in new.items():
        ov = old.get(k)
        if jsonable(ov) != jsonable(v):
            before[k], after[k] = ov, v
    return before, after


# ---------- locations ----------

LOCATION_CODE = re.compile(r"^[A-Z0-9]{1,6}(?:-[A-Z0-9]{1,6}){0,3}$")


def parse_code(code):
    """'W-S2-B05' -> room W, shelf 2, box 05. Free-form codes are allowed too."""
    code = code.strip().upper()
    parts = code.split("-")
    room = parts[0] if parts else ""
    shelf = next((p[1:] for p in parts[1:] if p.startswith("S")), "")
    box = next((p[1:] for p in parts[1:] if p.startswith("B")), "")
    return code, room, shelf, box


def locations(include_archived=False):
    rows = db.all_(
        "SELECT l.*, (SELECT count(*) FROM items i WHERE i.location_id = l.id AND NOT i.archived) AS item_count "
        "FROM locations l WHERE %s OR NOT l.archived ORDER BY l.code", (include_archived,))
    for r in rows:
        r["label"] = location_label(r)
    return rows


def get_location(location_id=None, code=None):
    if location_id:
        row = db.one("SELECT * FROM locations WHERE id = %s", (location_id,))
    else:
        row = db.one("SELECT * FROM locations WHERE upper(code) = upper(%s)", (code.strip(),))
    if row:
        row["label"] = location_label(row)
    return row


def create_location(code, actor, room="", shelf="", box="", note=""):
    code = code.strip().upper()
    if not LOCATION_CODE.match(code):
        raise StockError("A location code uses letters and digits separated by dashes, e.g. W-S2-B05.")
    if get_location(code=code):
        raise StockError(f"Location {code} already exists.")
    _, p_room, p_shelf, p_box = parse_code(code)
    with tx() as cur:
        cur.execute("INSERT INTO locations (code, room, shelf, box, note) VALUES (%s,%s,%s,%s,%s) RETURNING *",
                    (code, room or ROOM_NAMES.get(p_room, p_room), shelf or p_shelf, box or p_box, note))
        loc = cur.fetchone()
        record(cur, actor, "location", loc["id"], "create", f"Created location {code}", None,
               {"code": code, "room": loc["room"], "shelf": loc["shelf"], "box": loc["box"]})
    return loc


def update_location(location_id, fields, actor):
    allowed = {k: v for k, v in fields.items() if k in ("room", "shelf", "box", "note", "archived")}
    with tx() as cur:
        old = cur.execute("SELECT * FROM locations WHERE id = %s FOR UPDATE", (location_id,)).fetchone()
        if not old:
            raise StockError("No such location.")
        before, after = _diff(old, allowed)
        if after:
            sets = ", ".join(f"{k} = %s" for k in after)
            cur.execute(f"UPDATE locations SET {sets} WHERE id = %s", (*after.values(), location_id))
            record(cur, actor, "location", location_id, "update", f"Changed location {old['code']}", before, after)


ROOM_NAMES = {"W": "Workshop", "G": "Garage", "H": "Home office", "S": "Storage", "B": "Basement", "A": "Attic"}


def resolve_location(value, actor, create_codes=True):
    """Location given as id, code or free text -> (location_id, location_note)."""
    if value in (None, ""):
        return None, ""
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        loc = get_location(location_id=int(value))
        if not loc:
            raise StockError(f"No location with id {value}.")
        return loc["id"], ""
    text = str(value).strip()
    loc = get_location(code=text)
    if loc:
        return loc["id"], ""
    if create_codes and LOCATION_CODE.match(text.upper()) and "-" in text:
        return create_location(text, actor)["id"], ""
    return None, text[:200]


# ---------- items: reading ----------

ITEM_SELECT = """
SELECT i.*, l.code AS loc_code, l.room AS loc_room, l.shelf AS loc_shelf, l.box AS loc_box,
       COALESCE(h.held, 0) AS held,
       (SELECT p.uid FROM item_photos ip JOIN photos p ON p.id = ip.photo_id
         WHERE ip.item_id = i.id ORDER BY ip.is_primary DESC, ip.added_at LIMIT 1) AS photo_uid
FROM items i
LEFT JOIN locations l ON l.id = i.location_id
LEFT JOIN (SELECT item_id, sum(quantity) AS held FROM allocations
           WHERE closed_at IS NULL AND status IN ('reserved','built_in','lent','broken') GROUP BY item_id) h
       ON h.item_id = i.id
"""


def _enrich(row):
    row["free"] = max(Decimal(0), Decimal(row["quantity"]) - Decimal(row["held"] or 0))
    row["location"] = location_label({"code": row.get("loc_code"), "room": row.get("loc_room"),
                                      "shelf": row.get("loc_shelf"), "box": row.get("loc_box")})
    if row.get("location_note"):
        row["location"] = f"{row['location']} - {row['location_note']}" if row["location"] else row["location_note"]
    row["certainty"] = certainty(row)
    return row


def get_item(item_id):
    row = db.one(ITEM_SELECT + " WHERE i.id = %s", (item_id,))
    return _enrich(row) if row else None


def item_allocations(item_id, open_only=True):
    return db.all_(
        "SELECT a.*, p.name AS project_name FROM allocations a LEFT JOIN projects p ON p.id = a.project_id "
        "WHERE a.item_id = %s AND (NOT %s OR a.closed_at IS NULL) ORDER BY a.created_at DESC", (item_id, open_only))


def item_photos(item_id):
    return db.all_(
        "SELECT p.*, ip.region, ip.is_primary FROM item_photos ip JOIN photos p ON p.id = ip.photo_id "
        "WHERE ip.item_id = %s ORDER BY ip.is_primary DESC, ip.added_at", (item_id,))


def item_history(item_id, limit=100):
    return db.all_("SELECT * FROM history WHERE item_id = %s ORDER BY at DESC, id DESC LIMIT %s", (item_id, limit))


def item_public(row, detail=False):
    """Item as returned to the connector and the JSON API."""
    out = {
        "id": row["id"], "name": row["name"], "other_names": row["aliases"], "category": row["category"],
        "kind": row["kind"], "part_number": row["part_number"] or None, "manufacturer": row["manufacturer"] or None,
        "quantity": num(row["quantity"]), "unit": row["unit"], "free": num(row["free"]),
        "not_free": num(row["held"]) or 0,
        "quantity_range": [num(row["qty_low"]), num(row["qty_high"])] if row["qty_low"] is not None else None,
        "certainty": row["certainty"], "location": row["location"] or "location not recorded",
        "condition": row["condition"],
        "specs": {k: {"value": v.get("value"), "source": config.SPEC_SOURCES.get(v.get("source"), v.get("source"))}
                  for k, v in (row["specs"] or {}).items()},
        "page": f"{config.PUBLIC_URL}/items/{row['id']}",
    }
    if row["capabilities"]:
        out["capabilities"] = {k: {"value": v.get("value"), "source": config.SPEC_SOURCES.get(v.get("source"), v.get("source"))}
                               for k, v in row["capabilities"].items()}
    if row["contents"]:
        out["contents"] = row["contents"]
    if row["photo_missing"] or not row.get("photo_uid"):
        out["photo_missing"] = True
        out["add_photo_link"] = f"{config.PUBLIC_URL}/items/{row['id']}/photo"
    if row["archived"]:
        out["archived"] = True
        out["archived_reason"] = row["archived_reason"]
    if detail:
        out.update({
            "shop": row["shop"] or None, "price": num(row["price"]), "price_note": row["price_note"] or None,
            "quantity_note": row["qty_note"] or None, "notes": row["notes"] or None,
            "empty_container_grams": num(row["tare_grams"]), "unit_weight_grams": num(row["unit_weight_g"]),
            "created": row["created_at"].isoformat(), "updated": row["updated_at"].isoformat(),
        })
        out["not_free_details"] = [
            {"allocation_id": a["id"], "status": config.ALLOCATION_STATUSES.get(a["status"], a["status"]),
             "quantity": num(a["quantity"]), "project": a["project_name"], "project_id": a["project_id"],
             "note": a["note"] or None, "since": a["created_at"].date().isoformat()}
            for a in item_allocations(row["id"])]
        out = {k: v for k, v in out.items() if v is not None}
    return out


def search_items(query="", category="", location="", spec_filters=None, kind="", only_free=False,
                 include_archived=False, limit=50, offset=0, order="name"):
    """Returns (rows, total). Text matches name, other names (any language), part number, specs, contents."""
    where, params = [], []
    if not include_archived:
        where.append("NOT i.archived")
    if category:
        cats = [c.strip() for c in category.split(",") if c.strip()]
        where.append("i.category = ANY(%s)")
        params.append(cats)
    if kind:
        where.append("i.kind = %s")
        params.append(kind)
    if location:
        where.append("(upper(l.code) LIKE upper(%s) OR lower(i.location_note) LIKE lower(%s) OR lower(l.room) LIKE lower(%s))")
        params += [location.strip() + "%", "%" + location.strip() + "%", "%" + location.strip() + "%"]
    if only_free:
        where.append("i.quantity - COALESCE(h.held, 0) > 0")
    terms = query_terms(query or "")
    text_where = []
    for alts in terms:
        text_where.append("(" + " OR ".join("i.search_text LIKE %s" for _ in alts) + ")")
        params += [f"%{a}%" for a in alts]
    base = ITEM_SELECT + (" WHERE " + " AND ".join(where + text_where) if where + text_where else "")
    order_sql = {"name": "lower(i.name)", "updated": "i.updated_at DESC", "category": "i.category, lower(i.name)"}.get(order, "lower(i.name)")
    rank = ""
    if query:
        rank = "similarity(i.search_text, %s) DESC, "
    with tx() as cur:
        cur.execute(f"SELECT count(*) AS n FROM ({base}) s", params)
        total = cur.fetchone()["n"]
        cur.execute(base + f" ORDER BY {rank}{order_sql} LIMIT %s OFFSET %s",
                    params + ([fold(query)] if query else []) + [limit, offset])
        rows = [_enrich(r) for r in cur.fetchall()]
    if spec_filters:
        filtered = []
        for r in rows:
            ok = True
            for key, req in spec_filters.items():
                found = spec_lib.find_value({**(r["specs"] or {}), **(r["capabilities"] or {})}, key)
                if not found or spec_lib.check(req, found[1])[0] != "ok":
                    ok = False
                    break
            if ok:
                filtered.append(r)
        rows, total = filtered, len(filtered)
    return rows, total


def loose_search(query, limit=20, category=""):
    """Items matching ANY significant word, ranked by how many words match. Used when strict search finds little."""
    terms = [t for t in query_terms(query) if max(len(a) for a in t) >= 3]
    if not terms:
        return []
    score_parts, params = [], []
    for alts in terms:
        score_parts.append("(CASE WHEN " + " OR ".join("s.search_text LIKE %s" for _ in alts) + " THEN 1 ELSE 0 END)")
        params += [f"%{a}%" for a in alts]
    score = " + ".join(score_parts)
    cat_sql = ""
    if category:
        cat_sql = " AND i.category = %s"
    sql = (f"SELECT * FROM (SELECT s.*, ({score}) AS hits FROM ({ITEM_SELECT} WHERE NOT i.archived{cat_sql}) s) t "
           f"WHERE hits > 0 ORDER BY hits DESC, similarity(search_text, %s) DESC LIMIT %s")
    rows = db.all_(sql, params + ([category] if category else []) + [fold(query), limit])
    return [_enrich(r) for r in rows]


# ---------- items: writing ----------

def _search_text(cur, item):
    loc = None
    if item.get("location_id"):
        loc = cur.execute("SELECT code, room, shelf, box FROM locations WHERE id = %s", (item["location_id"],)).fetchone()
    spec_vals = " ".join(f"{k} {spec_lib.spec_value(v)}" for k, v in (item.get("specs") or {}).items())
    cap_vals = " ".join(f"{k} {spec_lib.spec_value(v)}" for k, v in (item.get("capabilities") or {}).items())
    return build_search_text(
        item.get("name"), " ".join(item.get("aliases") or []), item.get("part_number"), item.get("manufacturer"),
        config.CATEGORIES.get(item.get("category"), ""), item.get("kind"), spec_vals, cap_vals,
        item.get("contents"), item.get("notes"), item.get("location_note"),
        " ".join(str(v) for v in (loc or {}).values()))


def _clean_item_fields(data, actor, partial=False):
    """Validates and normalises incoming item fields."""
    out = {}
    for key, value in data.items():
        if key not in ITEM_FIELDS:
            continue
        if isinstance(value, str):
            value = value.replace("\x00", "").strip()
        out[key] = value
    if "location" in data:
        out["location_id"], note = resolve_location(data["location"], actor)
        if note:
            out["location_note"] = note
    if not partial and not out.get("name"):
        raise StockError("An item needs a name.")
    if "name" in out:
        out["name"] = out["name"][:200]
        if not out["name"]:
            raise StockError("The name cannot be empty.")
    if "aliases" in out:
        aliases = out["aliases"]
        if isinstance(aliases, str):
            aliases = [a for a in re.split(r"[;,\n]", aliases)]
        out["aliases"] = list(dict.fromkeys(a.strip()[:120] for a in aliases if a and a.strip()))[:20]
    if "category" in out and out["category"] not in config.CATEGORIES:
        guess = next((k for k, v in config.CATEGORIES.items() if fold(out["category"]) in (k, fold(v))), None)
        out["category"] = guess or "other"
    if "kind" in out and out["kind"] not in config.KINDS:
        out["kind"] = "part"
    if "condition" in out and out["condition"] not in config.CONDITIONS:
        out["condition"] = "good"
    if "unit" in out:
        u = fold(str(out["unit"]))
        out["unit"] = {"pc": "pcs", "piece": "pcs", "pieces": "pcs", "gab": "pcs", "metre": "m", "meter": "m",
                       "metres": "m", "meters": "m", "gram": "g", "grams": "g", "millilitre": "ml",
                       "milliliter": "ml", "millilitres": "ml"}.get(u, u)
        if out["unit"] not in config.UNITS:
            raise StockError("Unit must be one of pcs, m, g, ml.")
    if "qty_method" in out and out["qty_method"] not in config.QTY_METHODS:
        raise StockError("Quantity method must be counted, label, weighed, estimated or told.")
    for key in ("quantity", "qty_low", "qty_high", "price", "tare_grams", "unit_weight_g"):
        if key in out:
            if out[key] in ("", None):
                out[key] = None if key != "quantity" else Decimal(0)
            else:
                try:
                    out[key] = Decimal(str(out[key]).replace(",", "."))
                except Exception:
                    raise StockError(f"{key} must be a number.")
                if out[key] < 0:
                    raise StockError(f"{key} cannot be negative.")
    if "qty_date" in out:
        if isinstance(out["qty_date"], str):
            try:
                out["qty_date"] = date.fromisoformat(out["qty_date"][:10]) if out["qty_date"] else date.today()
            except ValueError:
                raise StockError("Date must look like 2026-12-25.")
    for key in JSON_FIELDS:
        if key in out:
            out[key] = spec_lib.clean_specs(out[key], default_source="user" if actor == "me" else "general_knowledge")
    if out.get("qty_method") == "estimated" and out.get("qty_low") is None and "quantity" in out:
        pass  # a range is welcome but not required
    if out.get("qty_method") and out["qty_method"] != "estimated" and "qty_low" not in out:
        out["qty_low"], out["qty_high"] = None, None
    return out


def create_item(data, actor, cur=None, summary=None):
    fields = _clean_item_fields(data, actor)
    fields.setdefault("qty_date", date.today())
    fields.setdefault("qty_method", "told")
    if fields.get("kind") in (None, "part"):
        if fields.get("category") == "machines":
            fields["kind"] = "machine"
        elif fields.get("category") in ("tools", "measuring"):
            fields["kind"] = "tool"
        elif fields.get("category") == "supplies":
            fields["kind"] = "supply"

    def _do(cur):
        fields["search_text"] = _search_text(cur, fields)
        cols = list(fields)
        cur.execute(f"INSERT INTO items ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING *",
                    [J(fields[c]) if c in JSON_FIELDS else fields[c] for c in cols])
        row = cur.fetchone()
        snap = {k: row[k] for k in ITEM_FIELDS}
        record(cur, actor, "item", row["id"], "create",
               summary or f"Added {row['name']}: {num(row['quantity'])} {row['unit']}", None, snap, item_id=row["id"])
        return row["id"]

    if cur is not None:
        return _do(cur)
    with tx() as c:
        return _do(c)


def update_item(item_id, data, actor, action="update", summary=None, cur=None):
    fields = _clean_item_fields(data, actor, partial=True)

    def _do(cur):
        old = cur.execute("SELECT * FROM items WHERE id = %s FOR UPDATE", (item_id,)).fetchone()
        if not old:
            raise StockError(f"No item with id {item_id}.")
        if "quantity" in fields and fields["quantity"] is not None:
            held = cur.execute("SELECT COALESCE(sum(quantity),0) AS h FROM allocations WHERE item_id=%s AND closed_at IS NULL "
                               "AND status = ANY(%s)", (item_id, list(HOLD_STATUSES))).fetchone()["h"]
            if fields["quantity"] < held:
                raise StockError(f"{num(held)} {old['unit']} of this item are reserved, built in, lent or broken; "
                                 f"the total cannot be lower. Return or release them first.")
        before, after = _diff(old, fields)
        if not after:
            return False
        merged = {**old, **after}
        after_search = _search_text(cur, merged)
        sets = ", ".join(f"{k} = %s" for k in after) + ", search_text = %s, updated_at = now()"
        cur.execute(f"UPDATE items SET {sets} WHERE id = %s",
                    [J(v) if k in JSON_FIELDS else v for k, v in after.items()] + [after_search, item_id])
        record(cur, actor, "item", item_id, action, summary or _summary(old, after), before, after, item_id=item_id)
        return True

    if cur is not None:
        return _do(cur)
    with tx() as c:
        return _do(c)


def _summary(old, after):
    if set(after) <= {"quantity", "qty_low", "qty_high", "qty_method", "qty_date", "qty_note"} and "quantity" in after:
        return f"{old['name']}: quantity {num(old['quantity'])} -> {num(after['quantity'])} {old['unit']}"
    names = ", ".join(k.replace("_", " ") for k in after if k not in ("qty_low", "qty_high"))
    return f"{old['name']}: changed {names}"


def change_quantity(item_id, mode, amount, actor, method=None, low=None, high=None, note="", when=None):
    """mode: add (new stock), remove (used up / gone), set (recount replacing the old number)."""
    item = get_item(item_id)
    if not item:
        raise StockError(f"No item with id {item_id}.")
    try:
        amount = Decimal(str(amount).replace(",", "."))
    except Exception:
        raise StockError("Amount must be a number.")
    if amount < 0:
        raise StockError("Amount cannot be negative; use mode 'remove'.")
    q = Decimal(item["quantity"])
    fields = {"qty_note": note or item["qty_note"]}
    if mode == "add":
        fields["quantity"] = q + amount
        if method:
            # mixing a counted bag into an estimated pile keeps the weaker method
            weaker = ["counted", "weighed", "label", "told", "estimated"]
            fields["qty_method"] = max(method, item["qty_method"], key=weaker.index) if item["qty_method"] in weaker and method in weaker else method
        if item["qty_low"] is not None:
            fields["qty_low"] = Decimal(item["qty_low"]) + amount
            fields["qty_high"] = Decimal(item["qty_high"]) + amount
        summary = f"{item['name']}: added {num(amount)} {item['unit']} ({num(q)} -> {num(q + amount)})"
    elif mode == "remove":
        if amount > Decimal(item["free"]):
            raise StockError(f"Only {num(item['free'])} {item['unit']} are free; {num(item['held'])} are reserved, "
                             f"built in, lent or broken.")
        fields["quantity"] = q - amount
        if item["qty_low"] is not None:
            fields["qty_low"] = max(Decimal(0), Decimal(item["qty_low"]) - amount)
            fields["qty_high"] = max(Decimal(0), Decimal(item["qty_high"]) - amount)
        summary = f"{item['name']}: removed {num(amount)} {item['unit']} ({num(q)} -> {num(q - amount)})"
    elif mode == "set":
        fields["quantity"] = amount
        fields["qty_method"] = method or "counted"
        fields["qty_date"] = when or date.today()
        if fields["qty_method"] == "estimated" and low is not None and high is not None:
            fields["qty_low"], fields["qty_high"] = low, high
        else:
            fields["qty_low"], fields["qty_high"] = None, None
        summary = f"{item['name']}: recount {num(q)} -> {num(amount)} {item['unit']} ({config.QTY_METHODS.get(fields['qty_method'])})"
    else:
        raise StockError("mode must be add, remove or set.")
    if mode in ("add", "remove") and when:
        fields["qty_date"] = when
    update_item(item_id, fields, actor, action=f"quantity_{mode}", summary=summary)
    return get_item(item_id)


def archive_item(item_id, actor, reason="", archived=True):
    item = get_item(item_id)
    if not item:
        raise StockError(f"No item with id {item_id}.")
    if archived and item["held"]:
        raise StockError("This item still has reserved, built-in, lent or broken quantities. Close them first.")
    update_item(item_id, {"archived": archived, "archived_reason": reason if archived else ""}, actor,
                action="archive" if archived else "unarchive",
                summary=f"{'Archived' if archived else 'Restored'} {item['name']}" + (f": {reason}" if reason else ""))


# ---------- duplicates ----------

def find_duplicates(name, aliases=(), part_number="", category="", limit=5, exclude_ids=()):
    """Existing items that could be the same thing: same part number, very similar name or other name."""
    candidates = {}
    if part_number:
        for r in db.all_(ITEM_SELECT + " WHERE NOT i.archived AND i.part_number <> '' AND "
                         "lower(regexp_replace(i.part_number, '[^a-zA-Z0-9]', '', 'g')) = lower(regexp_replace(%s, '[^a-zA-Z0-9]', '', 'g'))",
                         (part_number,)):
            candidates[r["id"]] = (1.0, "same part number", r)
    names = [n for n in [name, *aliases] if n]
    for n in names:
        rows = db.all_(
            "SELECT s.*, greatest(similarity(lower(s.name), lower(%s)), "
            "  COALESCE((SELECT max(similarity(lower(a), lower(%s))) FROM unnest(s.aliases) a), 0)) AS sim "
            f"FROM ({ITEM_SELECT} WHERE NOT i.archived) s ORDER BY sim DESC LIMIT 8", (n, n))
        for r in rows:
            sim = float(r["sim"])
            if sim >= 0.45 and (r["id"] not in candidates or candidates[r["id"]][0] < sim):
                candidates[r["id"]] = (sim, "similar name", r)
    out = []
    for item_id, (score, why, r) in sorted(candidates.items(), key=lambda kv: -kv[1][0]):
        if item_id in exclude_ids:
            continue
        if category and r["category"] != category and score < 0.8:
            continue
        r = _enrich(r)
        out.append({"item_id": item_id, "name": r["name"], "score": round(score, 2), "why": why,
                    "quantity": num(r["quantity"]), "free": num(r["free"]), "unit": r["unit"],
                    "location": r["location"], "certainty": r["certainty"]["text"]})
    return out[:limit]


# ---------- allocations (reserved, built in, lent, broken) ----------

def allocate(item_id, status, quantity, actor, project_id=None, note=""):
    if status not in HOLD_STATUSES:
        raise StockError("Status must be reserved, built_in, lent or broken.")
    quantity = Decimal(str(quantity))
    if quantity <= 0:
        raise StockError("Quantity must be more than 0.")
    with tx() as cur:
        item = cur.execute("SELECT * FROM items WHERE id = %s FOR UPDATE", (item_id,)).fetchone()
        if not item or item["archived"]:
            raise StockError(f"No active item with id {item_id}.")
        held = cur.execute("SELECT COALESCE(sum(quantity),0) AS h FROM allocations WHERE item_id=%s AND closed_at IS NULL "
                           "AND status = ANY(%s)", (item_id, list(HOLD_STATUSES))).fetchone()["h"]
        free = Decimal(item["quantity"]) - held
        if quantity > free:
            raise StockError(f"Only {num(free)} {item['unit']} of {item['name']} are free (total {num(item['quantity'])}, "
                             f"{num(held)} reserved/built in/lent/broken).")
        project = None
        if project_id:
            project = cur.execute("SELECT * FROM projects WHERE id = %s", (project_id,)).fetchone()
            if not project:
                raise StockError(f"No project with id {project_id}.")
        cur.execute("INSERT INTO allocations (item_id, project_id, status, quantity, note) VALUES (%s,%s,%s,%s,%s) RETURNING *",
                    (item_id, project_id, status, quantity, note))
        a = cur.fetchone()
        where = f" for project {project['name']}" if project else ""
        record(cur, actor, "allocation", a["id"], status,
               f"{item['name']}: {num(quantity)} {item['unit']} {config.ALLOCATION_STATUSES[status]}{where}" + (f" ({note})" if note else ""),
               None, {"status": status, "quantity": quantity, "project_id": project_id, "closed_at": None},
               item_id=item_id)
        return a


def close_allocation(allocation_id, new_status, actor, quantity=None, note=""):
    """returned / cancelled (back to free), consumed (used up: total goes down), built_in (a reservation is used)."""
    if new_status not in ("returned", "cancelled", "consumed", "built_in"):
        raise StockError("New status must be returned, cancelled, consumed or built_in.")
    with tx() as cur:
        a = cur.execute("SELECT * FROM allocations WHERE id = %s FOR UPDATE", (allocation_id,)).fetchone()
        if not a or a["closed_at"]:
            raise StockError(f"No open allocation with id {allocation_id}.")
        item = cur.execute("SELECT * FROM items WHERE id = %s FOR UPDATE", (a["item_id"],)).fetchone()
        qty = Decimal(str(quantity)) if quantity is not None else Decimal(a["quantity"])
        if qty <= 0 or qty > a["quantity"]:
            raise StockError(f"Quantity must be between 0 and {num(a['quantity'])}.")
        if qty < a["quantity"]:                     # split: the rest stays as it was
            cur.execute("UPDATE allocations SET quantity = quantity - %s WHERE id = %s", (qty, a["id"]))
            cur.execute("INSERT INTO allocations (item_id, project_id, status, quantity, note) VALUES (%s,%s,%s,%s,%s) RETURNING *",
                        (a["item_id"], a["project_id"], a["status"], qty, a["note"]))
            a = cur.fetchone()
        project = cur.execute("SELECT name FROM projects WHERE id = %s", (a["project_id"],)).fetchone() if a["project_id"] else None
        where = f" (project {project['name']})" if project else ""
        if new_status == "built_in":
            cur.execute("UPDATE allocations SET status = 'built_in', note = CASE WHEN %s <> '' THEN %s ELSE note END WHERE id = %s",
                        (note, note, a["id"]))
            record(cur, actor, "allocation", a["id"], "built_in", f"{item['name']}: {num(qty)} {item['unit']} used / built in{where}",
                   {"status": a["status"]}, {"status": "built_in"}, item_id=item["id"])
        else:
            cur.execute("UPDATE allocations SET status = %s, closed_at = now() WHERE id = %s", (new_status, a["id"]))
            record(cur, actor, "allocation", a["id"], new_status,
                   f"{item['name']}: {num(qty)} {item['unit']} {new_status}{where}" + (f" ({note})" if note else ""),
                   {"status": a["status"], "closed_at": None}, {"status": new_status, "closed_at": "now"}, item_id=item["id"])
            if new_status == "consumed":
                newq = max(Decimal(0), Decimal(item["quantity"]) - qty)
                cur.execute("UPDATE items SET quantity = %s, updated_at = now() WHERE id = %s", (newq, item["id"]))
                record(cur, actor, "item", item["id"], "quantity_remove",
                       f"{item['name']}: used up {num(qty)} {item['unit']} ({num(item['quantity'])} -> {num(newq)}){where}",
                       {"quantity": item["quantity"]}, {"quantity": newq}, item_id=item["id"])
        return a


# ---------- projects ----------

def projects(include_archived=False):
    return db.all_(
        "SELECT p.*, (SELECT count(*) FROM allocations a WHERE a.project_id = p.id AND a.closed_at IS NULL) AS open_parts "
        "FROM projects p WHERE %s OR p.status <> 'archived' ORDER BY p.updated_at DESC", (include_archived,))


def get_project(project_id):
    p = db.one("SELECT * FROM projects WHERE id = %s", (project_id,))
    if not p:
        return None
    p["parts"] = db.all_(
        "SELECT a.*, i.name AS item_name, i.unit FROM allocations a JOIN items i ON i.id = a.item_id "
        "WHERE a.project_id = %s ORDER BY a.closed_at NULLS FIRST, a.created_at", (project_id,))
    return p


def project_public(p):
    return {
        "id": p["id"], "name": p["name"], "description": p["description"], "status": p["status"],
        "notes": p["notes"] or None, "page": f"{config.PUBLIC_URL}/projects/{p['id']}",
        "build_list": p["build_list"],
        "parts": [{"allocation_id": a["id"], "item_id": a["item_id"], "item": a["item_name"], "quantity": num(a["quantity"]),
                   "unit": a["unit"], "status": a["status"], "open": a["closed_at"] is None, "note": a["note"] or None}
                  for a in p.get("parts", [])],
    }


def create_project(name, actor, description="", build_list=None, notes=""):
    name = (name or "").strip()[:200]
    if not name:
        raise StockError("A project needs a name.")
    with tx() as cur:
        cur.execute("INSERT INTO projects (name, description, build_list, notes) VALUES (%s,%s,%s,%s) RETURNING *",
                    (name, description, J(build_list or []), notes))
        p = cur.fetchone()
        record(cur, actor, "project", p["id"], "create", f"Created project {name}", None,
               {"name": name, "description": description, "status": "planning"})
        return p


def update_project(project_id, fields, actor):
    allowed = {k: v for k, v in fields.items() if k in ("name", "description", "status", "notes", "build_list")}
    if "status" in allowed and allowed["status"] not in ("planning", "building", "done", "archived"):
        raise StockError("Status must be planning, building, done or archived.")
    with tx() as cur:
        old = cur.execute("SELECT * FROM projects WHERE id = %s FOR UPDATE", (project_id,)).fetchone()
        if not old:
            raise StockError(f"No project with id {project_id}.")
        before, after = _diff(old, allowed)
        if after:
            sets = ", ".join(f"{k} = %s" for k in after) + ", updated_at = now()"
            cur.execute(f"UPDATE projects SET {sets} WHERE id = %s",
                        [J(v) if k == "build_list" else v for k, v in after.items()] + [project_id])
            record(cur, actor, "project", project_id, "update", f"Project {old['name']}: changed {', '.join(after)}",
                   before, after)


# ---------- undo ----------

UNDO_TABLES = {"item": "items", "allocation": "allocations", "project": "projects", "location": "locations"}


def undo(history_id, actor):
    """Puts back the fields one change touched. Later changes to other fields stay."""
    with tx() as cur:
        h = cur.execute("SELECT * FROM history WHERE id = %s FOR UPDATE", (history_id,)).fetchone()
        if not h:
            raise StockError("No such change.")
        if h["undone_by"]:
            raise StockError("This change was already undone.")
        if h["action"] == "undo":
            raise StockError("Undo the original change instead, or make the change again.")
        table = UNDO_TABLES[h["entity"]]
        row = cur.execute(f"SELECT * FROM {table} WHERE id = %s FOR UPDATE", (h["entity_id"],)).fetchone()
        if h["before"] is None:                     # creation -> archive / cancel, never delete
            if h["entity"] == "item":
                held = cur.execute("SELECT count(*) AS n FROM allocations WHERE item_id=%s AND closed_at IS NULL", (row["id"],)).fetchone()["n"]
                if held:
                    raise StockError("This item has open reservations; close them before undoing its creation.")
                changes = {"archived": True, "archived_reason": "creation undone"}
            elif h["entity"] == "allocation":
                changes = {"status": "cancelled", "closed_at": datetime.now(config.TZ)}
            elif h["entity"] == "project":
                changes = {"status": "archived"}
            else:
                changes = {"archived": True}
        else:
            changes = dict(h["before"])
            if h["entity"] == "allocation" and changes.get("closed_at") is None and "closed_at" in changes:
                changes["closed_at"] = None
        current = {k: row.get(k) for k in changes}
        if h["entity"] == "item" and "quantity" in changes:
            held = cur.execute("SELECT COALESCE(sum(quantity),0) AS h FROM allocations WHERE item_id=%s AND closed_at IS NULL "
                               "AND status = ANY(%s)", (row["id"], list(HOLD_STATUSES))).fetchone()["h"]
            if Decimal(str(changes["quantity"])) < held:
                raise StockError("Undoing this would leave less in stock than is reserved or built in.")
        sets = ", ".join(f"{k} = %s" for k in changes)
        values = [J(v) if k in JSON_FIELDS or k == "build_list" else v for k, v in changes.items()]
        cur.execute(f"UPDATE {table} SET {sets} WHERE id = %s", values + [row["id"]])
        if h["entity"] == "item":
            merged = cur.execute("SELECT * FROM items WHERE id = %s", (row["id"],)).fetchone()
            cur.execute("UPDATE items SET search_text = %s, updated_at = now() WHERE id = %s", (_search_text(cur, merged), row["id"]))
        undo_id = record(cur, actor, h["entity"], h["entity_id"], "undo", f"Undid: {h['summary']}", current, changes,
                         item_id=h["item_id"], undo_of=h["id"])
        cur.execute("UPDATE history SET undone_by = %s WHERE id = %s", (undo_id, h["id"]))
        return undo_id


def recent_history(limit=100, actor=None):
    if actor:
        return db.all_("SELECT * FROM history WHERE actor LIKE %s ORDER BY at DESC, id DESC LIMIT %s", (actor + "%", limit))
    return db.all_("SELECT * FROM history ORDER BY at DESC, id DESC LIMIT %s", (limit,))


# ---------- overview ----------

def overview():
    with tx() as cur:
        cats = cur.execute(
            "SELECT category, count(*) AS items, "
            "sum(CASE WHEN qty_method = 'estimated' THEN 1 ELSE 0 END) AS estimated, "
            "sum(CASE WHEN qty_date < current_date - %s::int THEN 1 ELSE 0 END) AS stale "
            "FROM items WHERE NOT archived GROUP BY category ORDER BY count(*) DESC",
            (db.get_setting("stale_days") or 365,)).fetchall()
        tools = cur.execute(ITEM_SELECT + " WHERE NOT i.archived AND i.kind IN ('tool','machine') ORDER BY i.kind DESC, i.name").fetchall()
        totals = cur.execute(
            "SELECT count(*) AS items, sum(CASE WHEN qty_method='estimated' THEN 1 ELSE 0 END) AS estimated, "
            "sum(CASE WHEN qty_method IN ('counted','weighed') THEN 1 ELSE 0 END) AS counted, "
            "sum(CASE WHEN qty_method='label' THEN 1 ELSE 0 END) AS label, "
            "sum(CASE WHEN qty_method='told' THEN 1 ELSE 0 END) AS told, "
            "sum(CASE WHEN photo_missing THEN 1 ELSE 0 END) AS photo_missing, "
            "sum(CASE WHEN qty_date < current_date - %s::int THEN 1 ELSE 0 END) AS stale "
            "FROM items WHERE NOT archived", (db.get_setting("stale_days") or 365,)).fetchone()
        held = cur.execute("SELECT status, count(*) AS n FROM allocations WHERE closed_at IS NULL GROUP BY status").fetchall()
        pending = cur.execute("SELECT count(*) AS n FROM intake_jobs WHERE status IN ('queued','analysing','ready')").fetchone()["n"]
    return {"categories": cats, "tools": [_enrich(t) for t in tools], "totals": totals, "held": held,
            "pending_reviews": pending, "locations": locations(), "projects": projects()}


# ---------- build check ----------

def _line_query(line):
    parts = [line.get("name", "")]
    return " ".join(p for p in parts if p)


def check_build(lines):
    """For each needed part/tool: what I have, substitutes with differing specs, free quantity, certainty,
    location and what is missing. Only finds and compares; the connected AI decides."""
    results = []
    stale_days = db.get_setting("stale_days") or 365
    for idx, line in enumerate(lines):
        name = (line.get("name") or "").strip()
        if not name:
            continue
        need = Decimal(str(line.get("quantity") or 1))
        unit = line.get("unit") or "pcs"
        must = line.get("must_have") or {}
        category = line.get("category") or ""
        strict, _ = search_items(name, limit=15)
        rows = {r["id"]: r for r in strict}
        for alt in line.get("other_names") or []:
            for r in search_items(alt, limit=10)[0]:
                rows.setdefault(r["id"], r)
        if len(rows) < 6:
            for r in loose_search(name, limit=12, category=category):
                rows.setdefault(r["id"], r)
        strict_ids = {r["id"] for r in strict}
        candidates = []
        for r in rows.values():
            pool = {**(r["specs"] or {}), **(r["capabilities"] or {})}
            spec_checks, differs, unknown = [], 0, 0
            for key, req in must.items():
                found = spec_lib.find_value(pool, key)
                if found:
                    status, why = spec_lib.check(req, found[1])
                    src = config.SPEC_SOURCES.get(found[2], found[2]) if found[2] else ""
                else:
                    status, why, src = "unknown", "not recorded for this item", ""
                differs += status == "differs"
                unknown += status == "unknown"
                spec_checks.append({"spec": key, "needed": req, "item_value": found[1] if found else None,
                                    "result": status, "note": why, "value_source": src or None})
            name_match = "strong" if r["id"] in strict_ids else "weak"
            if differs == 0 and unknown == 0 and name_match == "strong":
                fit = "match"
            elif differs == 0 and name_match == "strong":
                fit = "probable_match_specs_unknown"
            else:
                fit = "possible_substitute"
            not_free = [{"status": config.ALLOCATION_STATUSES.get(a["status"], a["status"]), "quantity": num(a["quantity"]),
                         "project": a["project_name"], "note": a["note"] or None}
                        for a in item_allocations(r["id"])]
            cert = certainty(r, stale_days)
            unit_note = None if r["unit"] == unit else f"stocked in {r['unit']}, needed in {unit}"
            candidates.append({
                "item_id": r["id"], "name": r["name"], "fit": fit, "name_match": name_match,
                "free": num(r["free"]), "total": num(r["quantity"]), "unit": r["unit"], "unit_note": unit_note,
                "quantity_range": [num(r["qty_low"]), num(r["qty_high"])] if r["qty_low"] is not None else None,
                "certainty": cert, "location": r["location"] or "location not recorded",
                "not_free": not_free or None, "spec_check": spec_checks or None,
                "differing_specs": [s["spec"] for s in spec_checks if s["result"] == "differs"] or None,
                "condition": r["condition"] if r["condition"] not in ("new", "good") else None,
                "category": r["category"], "page": f"{config.PUBLIC_URL}/items/{r['id']}",
                "_rank": (0 if fit == "match" else 1 if fit.startswith("probable") else 2, differs, -float(r["free"])),
            })
        candidates.sort(key=lambda c: c["_rank"])
        for c in candidates:
            c.pop("_rank")
            for k in [k for k, v in c.items() if v is None]:
                c.pop(k)
        matches = [c for c in candidates if c["fit"] == "match"]
        probable = [c for c in candidates if c["fit"] == "probable_match_specs_unknown"]
        subs = [c for c in candidates if c["fit"] == "possible_substitute"][:6]
        usable = [c for c in matches if c.get("unit", unit) == unit]
        free_total = sum(Decimal(str(c["free"])) for c in usable)
        missing = max(Decimal(0), need - free_total)
        uncertain = [c for c in usable if c["certainty"]["level"] == "low"]
        if matches and missing == 0:
            status = "have_enough"
        elif matches and free_total > 0:
            status = "have_some"
        elif probable:
            status = "check_specs"
        elif subs:
            status = "only_substitutes"
        else:
            status = "missing"
        to_check = []
        for c in uncertain:
            if free_total - Decimal(str(c["free"])) < need:       # the line depends on this uncertain number
                to_check.append(f"Please check {c['name']} at {c['location']}: {c['certainty']['text']}.")
        built_in_only = [c for c in candidates if c["free"] == 0 and c.get("not_free")]
        results.append({
            "line": idx + 1, "needed": {"name": name, "quantity": num(need), "unit": unit, "must_have": must or None,
                                        "kind": line.get("kind") or "part"},
            "status": status, "free_matching": num(free_total), "missing_quantity": num(missing),
            "matches": matches[:5], "probable_matches": probable[:5], "substitutes": subs,
            "held_elsewhere": [{"item_id": c["item_id"], "name": c["name"], "not_free": c["not_free"]} for c in built_in_only][:5] or None,
            "ask_user_to_check": to_check or None,
        })
    buy = [{"name": r["needed"]["name"], "quantity": r["missing_quantity"], "unit": r["needed"]["unit"],
            "status": r["status"]} for r in results if r["missing_quantity"] and r["status"] in ("missing", "only_substitutes", "have_some")]
    return {
        "checked_at": datetime.now(config.TZ).isoformat(timespec="minutes"),
        "lines": results,
        "summary": {
            "have_enough": sum(r["status"] == "have_enough" for r in results),
            "have_some": sum(r["status"] == "have_some" for r in results),
            "check_specs": sum(r["status"] == "check_specs" for r in results),
            "only_substitutes": sum(r["status"] == "only_substitutes" for r in results),
            "missing": sum(r["status"] == "missing" for r in results),
            "buy_candidates_before_substitutes": buy,
        },
        "how_to_read": ("'free' excludes parts reserved, built in, lent or broken. 'certainty.level' low means "
                        "estimated or old: ask me to check before relying on it. Substitutes are only candidates: "
                        "use them only when the differing specs are acceptable, and say what differs. "
                        "'probable_match_specs_unknown' means the name fits but a must-have spec is not recorded."),
    }
