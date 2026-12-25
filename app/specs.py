"""Spec values: parsing numbers with units and checking a requirement against an item's value.

Requirements look like "3.3V", ">=2A", "<= 40 mm", "3.3-5V", "I2C", "SPI or I2C", "200x200x200mm".
Item values look like "3.3-5 V", "I2C/SPI", "2000 mAh", "220x220x250 mm".
The result is ok / differs / unknown, with a short explanation. The connected AI does the final reasoning.
"""
import re

from .text import fold

PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0, "k": 1e3, "M": 1e6, "G": 1e9}
# unit spelling -> (base unit, factor)
UNITS = {
    "v": ("V", 1), "volt": ("V", 1), "a": ("A", 1), "amp": ("A", 1), "w": ("W", 1),
    "ohm": ("ohm", 1), "ω": ("ohm", 1), "r": ("ohm", 1), "f": ("F", 1), "hz": ("Hz", 1),
    "ah": ("Ah", 1), "wh": ("Wh", 1),
    "mm": ("mm", 1), "cm": ("mm", 10), "m": ("mm", 1000), "in": ("mm", 25.4), "um": ("mm", 0.001),
    "g": ("g", 1), "kg": ("g", 1000), "ml": ("ml", 1), "l": ("ml", 1000),
    "c": ("C", 1), "°c": ("C", 1), "b": ("B", 1), "bit": ("bit", 1), "dbi": ("dBi", 1), "db": ("dB", 1),
    "rpm": ("rpm", 1), "awg": ("AWG", 1), "%": ("%", 1), "s": ("s", 1), "pin": ("pin", 1), "pins": ("pin", 1),
}
NUM = r"(\d+(?:[.,]\d+)?)"
QTY_RE = re.compile(
    r"(?<![a-z0-9.])(\d+(?:[.,]\d+)?)\s*"
    r"(?:(?P<unit>°c|ohm|ω|volt|amp|dbi|db|rpm|awg|pins?|bit|ah|wh|hz|mm|cm|um|kg|ml|inch|in|\"|″|[vawfgrlcbs%]|m)"
    r"|(?P<prefix>[pnuµmkMG])(?P<eunit>ohm|ω|hz|ah|wh|bit|[vawfrb])?)?(?![a-z])",
    re.IGNORECASE)

KEY_SYNONYMS = {
    "voltage": ["voltage", "supply_voltage", "operating_voltage", "input_voltage", "vcc", "logic_level", "nominal_voltage"],
    "current": ["current", "max_current", "output_current", "rated_current", "current_rating"],
    "power": ["power", "wattage", "rated_power"],
    "capacity": ["capacity", "capacity_mah"],
    "interface": ["interface", "protocol", "bus", "communication"],
    "package": ["package", "footprint", "form_factor"],
    "size": ["size", "dimensions", "length", "diameter"],
    "material": ["material"],
    "resistance": ["resistance", "value"],
    "capacitance": ["capacitance", "value"],
    "build_volume": ["build_volume", "build_size", "print_volume", "work_area"],
    "nozzle": ["nozzle", "nozzle_diameter"],
    "materials": ["materials", "supported_materials", "filaments"],
    "frequency": ["frequency", "band", "frequency_range"],
    "range": ["range", "measuring_range", "measurement_range"],
    "accuracy": ["accuracy", "precision", "resolution"],
}


def norm_key(key):
    return re.sub(r"[^a-z0-9]+", "_", fold(key)).strip("_")


def related_keys(key):
    k = norm_key(key)
    keys = {k}
    for main, syns in KEY_SYNONYMS.items():
        if k == main or k in syns:
            keys.update([main, *syns])
    return keys


def quantities(text):
    """All numbers with their base unit: '3.3-5 V' -> [(3.3,'V'), (5.0,'V')]. Unitless numbers get unit ''."""
    s = str(text).replace("–", "-").replace("—", "-")
    out = []
    for m in QTY_RE.finditer(s):
        number = float(m.group(1).replace(",", "."))
        unit = (m.group("unit") or "").lower()
        prefix, eunit = m.group("prefix") or "", (m.group("eunit") or "").lower()
        if unit:
            if m.group("unit") == "M":                  # capital M after a number is mega (1M, 1MΩ)
                rest = s[m.end():m.end() + 3].lower()
                base, factor = ("ohm", 1e6) if rest.startswith(("ω", "ohm")) else ("", 1e6)
            else:
                base, factor = UNITS.get("in" if unit in ("inch", '"', "″") else unit, ("", 1))
        elif prefix:
            base, factor = UNITS.get(eunit, ("", 1)) if eunit else ("", 1)
            # 'M' is mega; a lone 'm' after a number without unit means milli only with a unit
            number *= PREFIX.get(prefix, PREFIX.get(prefix.lower(), 1)) if (eunit or prefix in "kKMG") else 1
        else:
            base, factor = "", 1
        out.append((number * factor, base))
    # a range like "3.3-5V": the first number takes the unit of the second
    if len(out) == 2 and out[0][1] == "" and out[1][1] and re.search(NUM + r"\s*-\s*" + NUM, s):
        out[0] = (out[0][0], out[1][1])
    return out


def dims(text):
    """'200x200x180 mm' -> [200, 200, 180] (in mm when a unit is given)."""
    s = fold(str(text)).replace("×", "x").replace("*", "x")
    m = re.search(NUM + r"\s*x\s*" + NUM + r"(?:\s*x\s*" + NUM + r")?\s*(mm|cm|m|in)?", s)
    if not m:
        return None
    factor = UNITS.get(m.group(4) or "mm")[1]
    return [float(g.replace(",", ".")) * factor for g in m.groups()[:3] if g]


def tokens(text):
    return set(re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", fold(str(text)).replace("i²c", "i2c")))


def check(requirement, value):
    """Compares one must-have spec with an item's value. Returns (status, explanation)."""
    if value in (None, ""):
        return "unknown", "not recorded for this item"
    req = str(requirement).strip()
    val = str(value)
    op_m = re.match(r"^(>=|<=|>|<|=|~|at least|min(?:imum)?|max(?:imum)?|up to|no more than)\s*", req, re.IGNORECASE)
    op = (op_m.group(1).lower() if op_m else "=")
    op = {"at least": ">=", "min": ">=", "minimum": ">=", "max": "<=", "maximum": "<=", "up to": "<=",
          "no more than": "<="}.get(op, op)
    body = req[op_m.end():] if op_m else req

    rd, vd = dims(body), dims(val)
    if rd and vd:
        rs, vs = sorted(rd, reverse=True), sorted(vd, reverse=True)
        if len(vs) >= len(rs):
            if op in (">=", ">", "="):
                ok = all(v >= r for v, r in zip(vs, rs))
            else:
                ok = all(v <= r for v, r in zip(vs, rs))
            return ("ok" if ok else "differs"), f"item {val} vs needed {req}"

    rq, vq = quantities(body), quantities(val)
    rq_units = {u for _, u in rq if u}
    vq_same = [n for n, u in vq if u in rq_units] if rq_units else [n for n, _ in vq]
    if rq and vq_same:
        lo, hi = min(vq_same), max(vq_same)
        need = [n for n, _ in rq]
        if op == ">=":
            ok = hi >= need[0] * 0.999
        elif op == ">":
            ok = hi > need[0]
        elif op == "<=":
            ok = lo <= need[0] * 1.001
        elif op == "<":
            ok = lo < need[0]
        elif len(need) >= 2:                       # needed range must fit inside the item's range
            ok = lo <= min(need) * 1.001 and hi >= max(need) * 0.999
        else:
            n = need[0]
            ok = (lo * 0.98 <= n <= hi * 1.02) if len(vq_same) >= 2 else abs(lo - n) <= abs(n) * 0.05
        return ("ok" if ok else "differs"), f"item {val} vs needed {req}"
    if rq and rq_units and vq and not vq_same:
        return "unknown", f"item value '{val}' has no comparable number for '{req}'"

    # text: any alternative of the requirement must be among the item's words
    alternatives = [a for a in re.split(r"\s*(?:/|,|\bor\b|\bvai\b|\|)\s*", fold(body)) if a.strip()]
    item_tokens = tokens(val)
    item_text = fold(val)
    for alt in alternatives:
        alt_tokens = tokens(alt)
        if alt_tokens and (alt_tokens <= item_tokens or alt.strip() in item_text):
            return "ok", f"item has {val}"
    return "differs", f"item {val} vs needed {req}"


def find_value(specs, key):
    """The item's value for a requirement key, using synonyms. Returns (key, value, source) or None."""
    if not specs:
        return None
    wanted = related_keys(key)
    for k, v in specs.items():
        if norm_key(k) in wanted:
            if isinstance(v, dict):
                return k, v.get("value"), v.get("source", "")
            return k, v, ""
    return None


def spec_value(v):
    return v.get("value") if isinstance(v, dict) else v


def clean_specs(raw, default_source="user"):
    """Normalises incoming specs to {key: {value, source}}; drops empty values."""
    out = {}
    if not raw:
        return out
    if isinstance(raw, list):                      # [{"key":..,"value":..,"source":..}]
        raw = {r.get("key", ""): r for r in raw if isinstance(r, dict)}
    for k, v in raw.items():
        key = norm_key(k)
        if not key:
            continue
        if isinstance(v, dict):
            value, source = v.get("value"), v.get("source") or default_source
        else:
            value, source = v, default_source
        if value in (None, "", []):
            continue
        if isinstance(value, list):
            value = ", ".join(str(x) for x in value)
        if source not in ("read", "label", "user", "general_knowledge"):
            source = default_source
        out[key] = {"value": str(value).strip()[:300], "source": source}
    return out
