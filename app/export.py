"""Spreadsheet export of everything: items, not-free quantities, projects, locations and history."""
import io

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from . import config, db, stock
from .stock import num


def _sheet(wb, title, header, rows):
    ws = wb.create_sheet(title)
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([("" if v is None else v) for v in r])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(header, 1):
        width = max([len(str(h))] + [len(str(r[i - 1] or "")) for r in rows[:300]]) + 2
        ws.column_dimensions[get_column_letter(i)].width = min(60, max(8, width))
    return ws


def _naive(v):
    return v.replace(tzinfo=None) if hasattr(v, "tzinfo") and v.tzinfo else v


def workbook_bytes():
    wb = Workbook()
    wb.remove(wb.active)
    items, _ = stock.search_items(include_archived=True, limit=100000)
    _sheet(wb, "Items", [
        "id", "name", "other names", "category", "kind", "part number", "manufacturer", "quantity", "unit", "free",
        "not free", "low", "high", "how known", "date known", "certainty", "location", "condition", "specs",
        "capabilities", "contents", "shop", "price EUR", "price note", "notes", "photo missing", "archived", "updated"],
        [[r["id"], r["name"], ", ".join(r["aliases"]), config.CATEGORIES.get(r["category"], r["category"]), r["kind"],
          r["part_number"], r["manufacturer"], num(r["quantity"]), r["unit"], num(r["free"]), num(r["held"]),
          num(r["qty_low"]), num(r["qty_high"]), config.QTY_METHODS.get(r["qty_method"]), r["qty_date"],
          r["certainty"]["level"], r["location"], r["condition"],
          "; ".join(f"{k}: {v.get('value')}" + (" (general knowledge)" if v.get("source") == "general_knowledge" else "")
                    for k, v in (r["specs"] or {}).items()),
          "; ".join(f"{k}: {v.get('value')}" for k, v in (r["capabilities"] or {}).items()),
          r["contents"], r["shop"], num(r["price"]), r["price_note"], r["notes"], "yes" if r["photo_missing"] else "",
          "yes" if r["archived"] else "", _naive(r["updated_at"])] for r in items])
    allocs = db.all_("SELECT a.*, i.name AS item, i.unit, p.name AS project FROM allocations a JOIN items i ON i.id = a.item_id "
                     "LEFT JOIN projects p ON p.id = a.project_id ORDER BY a.created_at")
    _sheet(wb, "Not free", ["id", "item id", "item", "quantity", "unit", "status", "project", "note", "since", "closed"],
           [[a["id"], a["item_id"], a["item"], num(a["quantity"]), a["unit"], a["status"], a["project"], a["note"],
             _naive(a["created_at"]), _naive(a["closed_at"])] for a in allocs])
    _sheet(wb, "Projects", ["id", "name", "status", "description", "notes", "created"],
           [[p["id"], p["name"], p["status"], p["description"], p["notes"], _naive(p["created_at"])]
            for p in stock.projects(include_archived=True)])
    _sheet(wb, "Locations", ["code", "room", "shelf", "box", "note", "items"],
           [[l["code"], l["room"], l["shelf"], l["box"], l["note"], l["item_count"]] for l in stock.locations(True)])
    hist = db.all_("SELECT * FROM history ORDER BY at DESC LIMIT 20000")
    _sheet(wb, "History", ["id", "when", "who", "what", "action", "undone"],
           [[h["id"], _naive(h["at"]), h["actor"], h["summary"], h["action"], "yes" if h["undone_by"] else ""] for h in hist])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
