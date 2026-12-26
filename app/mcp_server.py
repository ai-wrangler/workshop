"""The Workshop connector: a remote MCP server over the same database as the app.

It only finds and compares; the connected AI does the reasoning, so it makes no paid AI calls.
Nothing can be permanently deleted through it. Every change is written to history with the app's name.
"""
import json
import logging
from typing import Annotated, Literal

import anyio
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Image
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import config, oauth, photos, stock
from .stock import StockError, num

log = logging.getLogger("uvicorn.error")

INSTRUCTIONS = """\
Workshop is the owner's private inventory of their electronics and DIY workshop: Raspberry Pi and ESP32 \
boards, sensors, displays, cables and connectors, batteries and power, antennas, fasteners, raw materials, \
supplies (filament, solder, glue, tape), tools, machines and measuring equipment. It knows quantities, \
how sure each number is, and where each thing is (label codes like W-S2-B05 = room W, shelf 2, box 05). \
Use it whenever the owner plans a build, repair or purchase, or asks what they have or where something is.

Follow these rules without being asked:
1. Before you recommend buying anything for a build, call check_build with the whole list of parts, \
supplies and tools (quantities and must-have specs). Base the answer on its result: what the owner already \
has and where it is, possible substitutes, and only then what is really missing. Never present something \
as "to buy" if check_build found a free match.
2. Only the 'free' quantity is available. Parts reserved for a project, built into something, lent out or \
broken stay listed but are NOT free: never offer them as available (you may mention them).
3. Treat numbers as uncertain when certainty.level is 'low' (estimated, given as a range, or not checked \
for a long time) and be careful with 'medium' (told by the owner, or from a label on a pack that may be \
opened). Say how sure each important number is, and ask the owner to check the ones that decide whether \
something must be bought. Pass on the ask_user_to_check lines from check_build.
4. Suggest a substitute only when its specs allow it for this use, and always say what differs (for \
example "5 V logic, your design needs 3.3 V"). If a must-have spec is unknown, say so and say how to check.
5. Change stock only when the owner asks for it in this conversation: add_items, update_item, \
change_quantity, archive_item, create_project, reserve_parts, use_parts, return_parts and set_aside all \
change data. Searching, opening items and check_build never change anything. After a change, tell the \
owner exactly what changed; every change is in the app's history and can be undone there.
6. When adding items, never invent part numbers or ratings. Specs you did not read from the item or its \
label must have source 'general_knowledge'. Use quantity_method 'estimated' with a low-high range when \
nothing was counted. add_items checks for duplicates first; if it reports possible duplicates, ask the \
owner whether this is new stock to add or a recount that replaces the old number, then call it again \
with that decision.
7. Photos the owner sends in a chat cannot be passed on to this server. If they show you items to add, \
add what you can see with photo_missing=true and give them the add_photo_link from the result so they \
can attach the photo in the Workshop app.
8. Write item names in English and put Latvian names in other_names when you know them; search \
understands both languages.
"""

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
ADD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
CHANGE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

auth_settings = AuthSettings(
    issuer_url=config.PUBLIC_URL,
    resource_server_url=config.MCP_URL,
    required_scopes=[oauth.SCOPE],
    scopes_supported=[oauth.SCOPE],
    client_registration_options=ClientRegistrationOptions(
        enabled=True,
        valid_scopes=[oauth.SCOPE, "offline_access"],
        default_scopes=[oauth.SCOPE, "offline_access"],
    ),
    revocation_options=RevocationOptions(enabled=True),
    validate_token_resource=True,
)

mcp = MCPServer(
    "Workshop",
    title="Workshop",
    instructions=INSTRUCTIONS,
    website_url=config.PUBLIC_URL,
    version="1.0",
    auth_server_provider=oauth.WorkshopOAuthProvider(),
    auth=auth_settings,
)


def _actor():
    return oauth.actor_for(get_access_token())


async def _run(fn, *args, **kwargs):
    """Database work in a thread; StockError becomes a clear message for the AI instead of a crash."""
    def call():
        try:
            return fn(*args, **kwargs)
        except StockError as e:
            return {"ok": False, "error": str(e)}
    result = await anyio.to_thread.run_sync(call)
    log.info("MCP %s by %s", fn.__name__, _actor())
    return result


# ---------- argument models ----------

SpecDict = Annotated[dict[str, str], Field(description="Spec name -> value, e.g. {\"voltage\": \"3.3-5 V\", \"interface\": \"I2C\"}")]


class BuildLine(BaseModel):
    name: Annotated[str, Field(description="What is needed, in plain words, e.g. 'temperature sensor', 'ESP32 board', '18650 cell', 'soldering iron'")]
    quantity: Annotated[float, Field(gt=0, description="How many / how much is needed")] = 1
    unit: Annotated[Literal["pcs", "m", "g", "ml"], Field(description="pcs, m (metres), g (grams) or ml")] = "pcs"
    kind: Annotated[Literal["part", "supply", "tool", "machine"], Field(description="part, supply (filament, solder, glue...), tool or machine")] = "part"
    must_have: Annotated[dict[str, str], Field(description="Specs that must hold, e.g. {\"voltage\": \"3.3V\", \"interface\": \"I2C\", \"capacity\": \">=2000mAh\", \"build_volume\": \">=150x150x100mm\"}. Operators: >=, <=, >, <, ranges like 3.3-5V.")] = {}
    other_names: Annotated[list[str], Field(description="Other names or exact part numbers that would also do, e.g. ['DS18B20', 'BME280']")] = []
    category: Annotated[str, Field(description="Optional category hint: " + ", ".join(config.CATEGORIES))] = ""


class NewItem(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=200, description="English name, e.g. 'BME280 temperature/humidity/pressure sensor module'")]
    other_names: Annotated[list[str], Field(description="Other names, including the Latvian name, e.g. ['GY-BME280', 'temperatūras sensors']")] = []
    category: Annotated[str, Field(description="One of: " + ", ".join(config.CATEGORIES))] = "other"
    kind: Annotated[Literal["part", "lot", "tool", "machine", "supply"], Field(description="lot = a mixed container saved as one entry with a contents list")] = "part"
    quantity: Annotated[float, Field(ge=0)] = 1
    unit: Literal["pcs", "m", "g", "ml"] = "pcs"
    quantity_method: Annotated[Literal["counted", "label", "weighed", "estimated", "told"], Field(description="How the number is known. 'told' = the owner said it; 'estimated' needs quantity_low/high")] = "told"
    quantity_low: float | None = None
    quantity_high: float | None = None
    part_number: Annotated[str, Field(description="Only if actually read from the part or its label. Never guess.")] = ""
    manufacturer: str = ""
    specs: Annotated[dict[str, str | dict], Field(description="Key specs, e.g. {\"voltage\": {\"value\": \"3.3-5 V\", \"source\": \"general_knowledge\"}}. source: read | label | user | general_knowledge (default general_knowledge).")] = {}
    capabilities: Annotated[dict[str, str | dict], Field(description="Tools/machines: what they can do, e.g. build_volume, nozzle, materials, max_temperature, range, accuracy")] = {}
    contents: Annotated[str, Field(description="For a lot: what is inside, e.g. 'M2-M4 screws, mostly M3x8, some nuts'")] = ""
    condition: Literal["new", "good", "used", "worn", "needs_repair", "broken"] = "good"
    location: Annotated[str, Field(description="Location code like W-S2-B05 if known, or free text like 'blue box on the desk'")] = ""
    shop: str = ""
    price: float | None = None
    price_note: str = ""
    notes: str = ""
    photo_missing: Annotated[bool, Field(description="True when the item was added without a photo in the app (always true for photos seen in a chat)")] = True
    duplicate_decision: Annotated[Literal["ask", "new_item", "add_stock", "recount"], Field(description="ask (default): stop and report possible duplicates; new_item: create anyway; add_stock: add the quantity to duplicate_of; recount: replace duplicate_of's quantity")] = "ask"
    duplicate_of: Annotated[int | None, Field(description="Existing item id for add_stock / recount")] = None


class PartQty(BaseModel):
    item_id: int
    quantity: Annotated[float, Field(gt=0)]
    note: str = ""


class ReturnPart(BaseModel):
    allocation_id: Annotated[int | None, Field(description="A specific reservation/built-in record (from get_item or get_project)")] = None
    item_id: Annotated[int | None, Field(description="Or: the item, together with project_id")] = None
    quantity: Annotated[float | None, Field(gt=0, description="Part of it; default all")] = None


# ---------- read-only tools ----------

@mcp.tool(annotations=READ)
async def workshop_overview() -> dict:
    """Start here when you need a picture of the workshop: item counts per category, every tool and machine
    with what it can do (build size, nozzle, materials, ranges...), locations, open projects, and how much of
    the stock is only estimated or not checked for a long time. Read-only."""
    def work():
        o = stock.overview()
        t = o["totals"]
        return {
            "items": t["items"],
            "how_sure": {"counted_or_weighed": t["counted"] or 0, "from_labels": t["label"] or 0,
                         "told_by_owner": t["told"] or 0, "estimated": t["estimated"] or 0,
                         "not_checked_for_long": t["stale"] or 0, "photo_missing": t["photo_missing"] or 0},
            "categories": [{"category": c["category"], "label": config.CATEGORIES.get(c["category"], c["category"]),
                            "items": c["items"], "estimated": c["estimated"], "not_checked_for_long": c["stale"]}
                           for c in o["categories"]],
            "tools_and_machines": [{"id": r["id"], "name": r["name"], "kind": r["kind"], "free": num(r["free"]),
                                    "condition": r["condition"], "location": r["location"] or None,
                                    "capabilities": {k: v.get("value") for k, v in (r["capabilities"] or {}).items()} or None,
                                    "specs": {k: v.get("value") for k, v in (r["specs"] or {}).items()} or None}
                                   for r in o["tools"]],
            "not_free_now": {h["status"]: h["n"] for h in o["held"]},
            "locations": [{"code": l["code"], "label": l["label"], "items": l["item_count"]} for l in o["locations"]],
            "projects": [{"id": p["id"], "name": p["name"], "status": p["status"], "open_parts": p["open_parts"]}
                         for p in o["projects"]],
            "photo_reviews_waiting": o["pending_reviews"],
            "categories_available": config.CATEGORIES,
            "app": config.PUBLIC_URL,
        }
    return await _run(work)


@mcp.tool(annotations=READ)
async def search_items(
    query: Annotated[str, Field(max_length=200, description="Words in English or Latvian, part numbers, specs: 'ESP32', 'rezistori 10k', 'M3 screw', '18650'")] = "",
    category: Annotated[str, Field(description="Optional, comma-separated: " + ", ".join(config.CATEGORIES))] = "",
    location: Annotated[str, Field(description="Optional location code prefix (W-S2) or text")] = "",
    specs: Annotated[dict[str, str], Field(description="Optional spec filters, e.g. {\"voltage\": \"3.3V\", \"interface\": \"I2C\"}")] = {},
    only_free: Annotated[bool, Field(description="Only items with free quantity")] = False,
    include_archived: bool = False,
    limit: Annotated[int, Field(ge=1, le=100)] = 25,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict:
    """Find items by text (any language), category, location and specs. Returns quantity, free quantity,
    certainty, location and key specs for each. For planning a build use check_build instead. Read-only."""
    def work():
        rows, total = stock.search_items(query, category, location, specs or None, only_free=only_free,
                                         include_archived=include_archived, limit=limit, offset=offset)
        res = {"total": total, "returned": len(rows), "items": [stock.item_public(r) for r in rows]}
        if total > offset + len(rows):
            res["more"] = f"Call again with offset={offset + len(rows)} for more."
        if not rows and query:
            loose = stock.loose_search(query, limit=10)
            if loose:
                res["closest_partial_matches"] = [stock.item_public(r) for r in loose]
        return res
    return await _run(work)


@mcp.tool(annotations=READ, structured_output=False)
async def get_item(
    item_id: int,
    include_photo: Annotated[bool, Field(description="Also return the item's main photo (about 1280 px)")] = False,
    include_history: Annotated[bool, Field(description="Also return the last 20 changes")] = False,
):
    """Open one item: all fields, specs with where each value came from, what is not free and why (project,
    built in, lent, broken), and optionally its photo and change history. Read-only."""
    def work():
        row = stock.get_item(item_id)
        if not row:
            return None, None
        data = stock.item_public(row, detail=True)
        if include_history:
            data["history"] = [{"at": h["at"].isoformat(timespec="minutes"), "by": h["actor"], "change": h["summary"],
                                "undone": bool(h["undone_by"])} for h in stock.item_history(item_id, 20)]
        img = None
        if include_photo and row.get("photo_uid"):
            p = photos.get_photo(row["photo_uid"])
            img = photos.variant_path(p, "medium").read_bytes()
        return data, img
    data, img = await anyio.to_thread.run_sync(work)
    if data is None:
        return json.dumps({"ok": False, "error": f"No item with id {item_id}."})
    out = [json.dumps(data, ensure_ascii=False, default=str)]
    if img:
        out.append(Image(data=img, format="jpeg"))
    elif include_photo:
        out.append("This item has no photo yet.")
    return out


@mcp.tool(annotations=READ)
async def check_build(
    lines: Annotated[list[BuildLine], Field(min_length=1, max_length=60, description="Everything the build needs: parts, supplies and tools")],
) -> dict:
    """ALWAYS call this before recommending that the owner buy anything for a build. Give the full list of
    parts, supplies and tools with quantities and must-have specs. For each line it returns: matching items
    with free quantity, how certain that number is, and where they are; probable matches whose specs are not
    recorded; possible substitutes with the specs that differ; items that exist but are not free (reserved,
    built in, lent, broken); the missing quantity; and which numbers the owner should check. It only finds and
    compares: you decide what fits, and you must say what differs for any substitute. Read-only."""
    return await _run(stock.check_build, [l.model_dump() for l in lines])


@mcp.tool(annotations=READ)
async def list_projects(include_archived: bool = False) -> dict:
    """Build projects with their status and how many part records are open. Read-only."""
    def work():
        return {"projects": [{"id": p["id"], "name": p["name"], "status": p["status"], "description": p["description"],
                              "open_parts": p["open_parts"], "page": f"{config.PUBLIC_URL}/projects/{p['id']}"}
                             for p in stock.projects(include_archived)]}
    return await _run(work)


@mcp.tool(annotations=READ)
async def get_project(project_id: int) -> dict:
    """One project: description, saved build list, and every reserved / built-in / returned part. Read-only."""
    def work():
        p = stock.get_project(project_id)
        return stock.project_public(p) if p else {"ok": False, "error": f"No project with id {project_id}."}
    return await _run(work)


# ---------- tools that change data (only when the owner asks) ----------

@mcp.tool(annotations=ADD)
async def add_items(
    items: Annotated[list[NewItem], Field(min_length=1, max_length=100)],
) -> dict:
    """Add one or many items. Only when the owner asks you to add them. Each item is first checked for
    duplicates (same part number or very similar name). With duplicate_decision='ask' (default) a possible
    duplicate is NOT written: it comes back under needs_decision, and you ask the owner whether it is new
    stock to add (add_stock) or a recount that replaces the old number (recount), or a different item
    (new_item), then call again with that decision and duplicate_of. Never invent part numbers or ratings;
    mark specs not read from the item as general_knowledge. For items seen in a chat photo keep
    photo_missing=true and give the owner the add_photo_link."""
    actor = _actor()

    def work():
        added, updated, needs = [], [], []
        for idx, it in enumerate(items):
            d = it.model_dump()
            for k in ("specs", "capabilities"):
                d[k] = {key: (v if isinstance(v, dict) else {"value": v, "source": "general_knowledge"})
                        for key, v in (d[k] or {}).items()}
            fields = {
                "name": d["name"], "aliases": d["other_names"], "category": d["category"], "kind": d["kind"],
                "quantity": d["quantity"], "unit": d["unit"], "qty_method": d["quantity_method"],
                "qty_low": d["quantity_low"], "qty_high": d["quantity_high"], "part_number": d["part_number"],
                "manufacturer": d["manufacturer"], "specs": d["specs"], "capabilities": d["capabilities"],
                "contents": d["contents"], "condition": d["condition"], "shop": d["shop"], "price": d["price"],
                "price_note": d["price_note"], "notes": d["notes"], "photo_missing": d["photo_missing"],
            }
            if d["location"]:
                fields["location"] = d["location"]
            decision = d["duplicate_decision"]
            try:
                if decision == "ask":
                    dups = stock.find_duplicates(d["name"], d["other_names"], d["part_number"], d["category"])
                    if dups:
                        needs.append({"index": idx, "name": d["name"], "possible_duplicates": dups,
                                      "question": "Is this new stock to add to an existing item, a recount that "
                                                  "replaces its number, or a different item?"})
                        continue
                    decision = "new_item"
                if decision in ("add_stock", "recount"):
                    if not d["duplicate_of"]:
                        raise StockError("duplicate_of is needed for add_stock and recount.")
                    if decision == "add_stock":
                        row = stock.change_quantity(d["duplicate_of"], "add", d["quantity"], actor,
                                                    method=d["quantity_method"], note=d["notes"])
                    else:
                        row = stock.change_quantity(d["duplicate_of"], "set", d["quantity"], actor,
                                                    method=d["quantity_method"], low=d["quantity_low"],
                                                    high=d["quantity_high"], note=d["notes"])
                    updated.append({"index": idx, "decision": decision, "item": stock.item_public(row)})
                else:
                    new_id = stock.create_item(fields, actor)
                    added.append({"index": idx, "item": stock.item_public(stock.get_item(new_id))})
            except StockError as e:
                needs.append({"index": idx, "name": d["name"], "error": str(e)})
        res = {"added": added, "updated": updated, "needs_decision": needs,
               "note": "Every change is in the app history and can be undone there."}
        missing = [a["item"]["add_photo_link"] for a in added if a["item"].get("add_photo_link")]
        if missing:
            res["add_photo_links"] = missing
        return res
    return await _run(work)


@mcp.tool(annotations=CHANGE)
async def update_item(
    item_id: int,
    name: str | None = None,
    other_names: Annotated[list[str] | None, Field(description="Replaces the list of other names")] = None,
    category: str | None = None,
    part_number: Annotated[str | None, Field(description="Only if read from the part or label")] = None,
    manufacturer: str | None = None,
    specs: Annotated[dict[str, str | dict] | None, Field(description="Specs to set or change (merged into existing). Empty string value removes a spec.")] = None,
    capabilities: Annotated[dict[str, str | dict] | None, Field(description="Capabilities to set or change (merged)")] = None,
    contents: str | None = None,
    condition: Literal["new", "good", "used", "worn", "needs_repair", "broken"] | None = None,
    location: Annotated[str | None, Field(description="Location code like W-S2-B05 or free text")] = None,
    shop: str | None = None,
    price: float | None = None,
    price_note: str | None = None,
    notes: str | None = None,
) -> dict:
    """Change an item's details (not its quantity: use change_quantity). Only when the owner asks. Specs and
    capabilities are merged into the existing ones. The change is recorded and can be undone in the app."""
    actor = _actor()

    def work():
        row = stock.get_item(item_id)
        if not row:
            raise StockError(f"No item with id {item_id}.")
        fields = {k: v for k, v in {"name": name, "aliases": other_names, "category": category,
                                    "part_number": part_number, "manufacturer": manufacturer, "contents": contents,
                                    "condition": condition, "shop": shop, "price": price, "price_note": price_note,
                                    "notes": notes}.items() if v is not None}
        if location is not None:
            fields["location"] = location
        for key, given in (("specs", specs), ("capabilities", capabilities)):
            if given is not None:
                merged = dict(row[key] or {})
                for k, v in given.items():
                    if v in ("", None):
                        merged.pop(k, None)
                    else:
                        merged[k] = v if isinstance(v, dict) else {"value": v, "source": "general_knowledge"}
                fields[key] = merged
        changed = stock.update_item(item_id, fields, actor)
        return {"ok": True, "changed": bool(changed), "item": stock.item_public(stock.get_item(item_id), detail=True)}
    return await _run(work)


@mcp.tool(annotations=CHANGE)
async def change_quantity(
    item_id: int,
    mode: Annotated[Literal["add", "remove", "set"], Field(description="add = new stock arrived; remove = used up, gone or thrown away; set = recount that replaces the old number")],
    amount: Annotated[float, Field(ge=0)],
    method: Annotated[Literal["counted", "label", "weighed", "estimated", "told"] | None, Field(description="How the new number is known (for set: default counted)")] = None,
    low: Annotated[float | None, Field(description="For an estimate: lowest plausible")] = None,
    high: Annotated[float | None, Field(description="For an estimate: highest plausible")] = None,
    note: str = "",
) -> dict:
    """Change how much of an item there is. Only when the owner asks. To reserve or build parts into a
    project use reserve_parts / use_parts instead, so they stay listed but not free."""
    actor = _actor()

    def work():
        row = stock.change_quantity(item_id, mode, amount, actor, method=method, low=low, high=high, note=note)
        return {"ok": True, "item": stock.item_public(row)}
    return await _run(work)


@mcp.tool(annotations=CHANGE)
async def archive_item(
    item_id: int,
    reason: Annotated[str, Field(description="Why, e.g. 'used up', 'sold', 'thrown away', 'duplicate of 12'")],
    restore: Annotated[bool, Field(description="True to bring an archived item back")] = False,
) -> dict:
    """Hide an item that is gone (archive), or bring it back. Only when the owner asks. Nothing is deleted:
    archived items keep their history and can be restored."""
    actor = _actor()

    def work():
        stock.archive_item(item_id, actor, reason, archived=not restore)
        return {"ok": True, "item": stock.item_public(stock.get_item(item_id))}
    return await _run(work)


@mcp.tool(annotations=ADD)
async def create_project(
    name: str,
    description: str = "",
    build_list: Annotated[list[BuildLine], Field(description="Optional: the lines you checked with check_build")] = [],
) -> dict:
    """Create a build project, when the owner asks to start or save one. Then use reserve_parts for the
    parts they want to set aside for it."""
    actor = _actor()

    def work():
        p = stock.create_project(name, actor, description, [l.model_dump() for l in build_list])
        return {"ok": True, "project": stock.project_public(stock.get_project(p["id"]))}
    return await _run(work)


@mcp.tool(annotations=ADD)
async def reserve_parts(
    project_id: int,
    parts: Annotated[list[PartQty], Field(min_length=1, max_length=60)],
) -> dict:
    """Reserve free parts for a project, when the owner asks. Reserved parts stay listed but are no longer
    free. Fails for a line if not enough is free."""
    actor = _actor()

    def work():
        done, failed = [], []
        for p in parts:
            try:
                a = stock.allocate(p.item_id, "reserved", p.quantity, actor, project_id=project_id, note=p.note)
                done.append({"allocation_id": a["id"], "item_id": p.item_id, "quantity": p.quantity})
            except StockError as e:
                failed.append({"item_id": p.item_id, "error": str(e)})
        return {"reserved": done, "failed": failed}
    return await _run(work)


@mcp.tool(annotations=CHANGE)
async def use_parts(
    project_id: int,
    parts: Annotated[list[PartQty], Field(min_length=1, max_length=60)],
    used_up: Annotated[bool, Field(description="True for supplies that are consumed (solder, filament, glue): the total goes down. False (default): parts are built into the project and stay listed as built in.")] = False,
) -> dict:
    """Mark parts as used in a project, when the owner says so. Uses the project's reservations first; if
    there is none, takes free stock. Built-in parts stay listed but never count as free again until returned."""
    actor = _actor()

    def work():
        done, failed = [], []
        for p in parts:
            try:
                remaining = p.quantity
                open_res = [a for a in stock.item_allocations(p.item_id)
                            if a["project_id"] == project_id and a["status"] == "reserved"]
                for a in open_res:
                    if remaining <= 0:
                        break
                    take = min(remaining, float(a["quantity"]))
                    stock.close_allocation(a["id"], "consumed" if used_up else "built_in", actor, quantity=take)
                    remaining -= take
                if remaining > 0:
                    a = stock.allocate(p.item_id, "built_in", remaining, actor, project_id=project_id, note=p.note)
                    if used_up:
                        stock.close_allocation(a["id"], "consumed", actor)
                done.append({"item_id": p.item_id, "quantity": p.quantity, "as": "used up" if used_up else "built in"})
            except StockError as e:
                failed.append({"item_id": p.item_id, "error": str(e)})
        return {"used": done, "failed": failed}
    return await _run(work)


@mcp.tool(annotations=CHANGE)
async def return_parts(
    parts: Annotated[list[ReturnPart], Field(min_length=1, max_length=60)],
    project_id: Annotated[int | None, Field(description="Needed when parts are given by item_id")] = None,
) -> dict:
    """Make reserved, built-in, lent or broken quantities free again (returned to stock), when the owner asks:
    e.g. a project is taken apart, a reservation is cancelled, or a lent tool came back."""
    actor = _actor()

    def work():
        done, failed = [], []
        for p in parts:
            try:
                if p.allocation_id:
                    targets = [(p.allocation_id, p.quantity)]
                elif p.item_id and project_id:
                    remaining = p.quantity
                    targets = []
                    for a in stock.item_allocations(p.item_id):
                        if a["project_id"] != project_id:
                            continue
                        take = float(a["quantity"]) if remaining is None else min(remaining, float(a["quantity"]))
                        if take <= 0:
                            break
                        targets.append((a["id"], take))
                        if remaining is not None:
                            remaining -= take
                    if not targets:
                        raise StockError(f"Item {p.item_id} has nothing open in project {project_id}.")
                else:
                    raise StockError("Give allocation_id, or item_id together with project_id.")
                for aid, qty in targets:
                    stock.close_allocation(aid, "returned", actor, quantity=qty)
                    done.append({"allocation_id": aid, "quantity": qty})
            except StockError as e:
                failed.append({"part": p.model_dump(), "error": str(e)})
        return {"returned": done, "failed": failed}
    return await _run(work)


@mcp.tool(annotations=ADD)
async def set_aside(
    item_id: int,
    quantity: Annotated[float, Field(gt=0)],
    status: Annotated[Literal["built_in", "lent", "broken"], Field(description="built_in = built into something outside a project; lent = lent to someone; broken = kept but not usable")],
    note: Annotated[str, Field(description="Built into what / lent to whom / what is broken")],
) -> dict:
    """Mark part of an item's quantity as not free outside any project (built into something, lent out, or
    broken), when the owner says so. It stays listed. Undo with return_parts using the allocation_id."""
    actor = _actor()

    def work():
        a = stock.allocate(item_id, status, quantity, actor, note=note)
        return {"ok": True, "allocation_id": a["id"], "item": stock.item_public(stock.get_item(item_id))}
    return await _run(work)


# ---------- HTTP app ----------

def transport_security():
    host = config.PUBLIC_URL.split("://", 1)[1]
    return TransportSecuritySettings(
        allowed_hosts=[host, "127.0.0.1:*", "localhost:*", "testserver"],
        allowed_origins=[
            config.PUBLIC_URL, "https://claude.ai", "https://claude.com",
            "https://chatgpt.com", "https://chat.openai.com",
            "https://gemini.google.com", "https://grok.com", "https://x.com",
            "https://www.perplexity.ai", "https://perplexity.ai",
            "http://127.0.0.1:*", "http://localhost:*",
        ],
    )


mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                  transport_security=transport_security(), host="0.0.0.0")
