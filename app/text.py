"""Text helpers for search: accent folding, Latvian word endings and a small EN<->LV workshop glossary.

Search must find items by their Latvian names. Items can carry Latvian aliases, and on top of that
the glossary below adds the usual Latvian/English word for common workshop terms to every item's
search text and to every query, so "rezistori" finds "resistor" and "screw" finds "skrūves".
"""
import re
import unicodedata

# English stem -> Latvian stems (folded, without diacritics). Stems match as prefixes.
GLOSSARY = {
    "resistor": ["rezistor", "pretestib"],
    "capacitor": ["kondensator"],
    "inductor": ["induktivit", "droseli"],
    "diode": ["diod"],
    "led": ["gaismas diod", "led"],
    "transistor": ["tranzistor"],
    "mosfet": ["mosfet", "lauktranzistor"],
    "relay": ["relej"],
    "switch": ["sledz", "slegs"],
    "button": ["pog", "taustin"],
    "potentiometer": ["potenciometr"],
    "fuse": ["drosinataj"],
    "crystal": ["kvarc", "rezonator"],
    "chip": ["mikroshem", "cip"],
    "board": ["plate", "plates", "plat"],
    "breadboard": ["maketplate", "maketesanas"],
    "module": ["modul"],
    "sensor": ["sensor", "devej"],
    "temperature": ["temperatur"],
    "humidity": ["mitrum"],
    "pressure": ["spiedien"],
    "light": ["gaism"],
    "motion": ["kustib"],
    "distance": ["attalum"],
    "display": ["displej", "ekran"],
    "screen": ["ekran", "displej"],
    "cable": ["kabel", "vad"],
    "wire": ["vad", "stiepl"],
    "connector": ["savienotaj", "konektor", "spraudn"],
    "plug": ["spraudn"],
    "socket": ["ligzd", "rozet"],
    "header": ["tapin", "kontaktrind"],
    "jumper": ["dzemper", "parvienojum"],
    "terminal": ["spail", "klem"],
    "battery": ["akumulator", "baterij"],
    "charger": ["ladetaj"],
    "power supply": ["barosanas blok", "barotaj"],
    "power": ["barosan", "jaud"],
    "voltage": ["spriegum"],
    "current": ["strav"],
    "regulator": ["regulator", "stabilizator"],
    "converter": ["parveidotaj", "konvertor"],
    "solar": ["saules"],
    "antenna": ["anten"],
    "motor": ["motor", "dzinej"],
    "servo": ["servo", "servoprievad"],
    "fan": ["ventilator"],
    "speaker": ["skalrun"],
    "buzzer": ["zummer", "pikstul"],
    "microphone": ["mikrofon"],
    "camera": ["kamer"],
    "tool": ["instrument", "riks", "rik"],
    "screwdriver": ["skruvgriez"],
    "pliers": ["knaibl", "stang"],
    "cutter": ["griez", "knaibl"],
    "tweezers": ["pincet"],
    "soldering iron": ["lodamur"],
    "solder": ["lodalv", "alva", "lodet"],
    "flux": ["kusn", "flus"],
    "multimeter": ["multimetr", "testeri"],
    "oscilloscope": ["osciloskop"],
    "caliper": ["bidmer", "suplmer"],
    "drill": ["urb"],
    "saw": ["zag"],
    "file": ["vile"],
    "hammer": ["amur", "veseri"],
    "printer": ["printer", "drukatav"],
    "3d printer": ["3d printer"],
    "filament": ["filament", "plastmas", "diegs"],
    "nozzle": ["sprausl", "dizn"],
    "screw": ["skruv"],
    "bolt": ["bultskruv", "skruv"],
    "nut": ["uzgriezn"],
    "washer": ["paplaksn"],
    "standoff": ["distancier", "statnit"],
    "spacer": ["distancier"],
    "rivet": ["kniedes", "knied"],
    "nail": ["nagl"],
    "glue": ["lim"],
    "tape": ["lent", "skoc"],
    "heat shrink": ["termocaurul", "sarukosa"],
    "zip tie": ["savilc", "stiprinajum"],
    "magnet": ["magnet"],
    "aluminium": ["alumin"],
    "aluminum": ["alumin"],
    "copper": ["var"],
    "steel": ["teraud"],
    "plywood": ["finier", "saplaksn"],
    "wood": ["koks", "koka"],
    "plastic": ["plastmas"],
    "acrylic": ["akril", "plekiglas"],
    "box": ["kaste", "kast", "kastit"],
    "case": ["korpus", "kaste"],
    "enclosure": ["korpus"],
    "shelf": ["plaukt"],
    "drawer": ["atvilkn"],
    "spool": ["spol"],
    "reel": ["rull", "spol"],
    "bag": ["maiss", "maisin"],
    "logger": ["registrator", "reģistrātor"],
    "clock": ["pulkstent", "pulkst"],
    "keyboard": ["tastatur"],
    "usb": ["usb"],
}

_LV_ENDINGS = ("iem", "am", "em", "im", "um", "os", "as", "es", "is", "us", "ai", "ei", "a", "e", "i", "u", "s", "o")
STOPWORDS = {"a", "an", "the", "and", "or", "of", "for", "with", "to", "in", "on", "un", "ar", "par", "no",
             "uz", "vai", "ka", "kas", "pcs", "gab", "x"}


def fold(text):
    """Lower case without diacritics: 'Skrūves M3' -> 'skruves m3'."""
    text = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch)).replace("ß", "ss")


GLOSSARY = {fold(en): sorted({fold(v) for v in lv}) for en, lv in GLOSSARY.items()}


def words(text):
    return re.findall(r"[a-z0-9][a-z0-9.\-+/]*", fold(text))


def stem(word):
    """Drops a Latvian (or English plural) ending from longer words so inflected forms match."""
    if len(word) < 5 or any(ch.isdigit() for ch in word):
        return word
    if word.endswith("ies") and len(word) > 5:
        return word[:-3]
    for ending in _LV_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


def translations(text):
    """Glossary words in the other language for everything that appears in the text."""
    f = " " + " ".join(words(text)) + " "
    out = set()
    for en, lv_list in GLOSSARY.items():
        variants = [en] + lv_list
        if any(f" {v}" in f for v in variants):
            out.update(variants)
    return out


def build_search_text(*parts):
    """Folded text of all parts plus glossary translations, stored on each item."""
    base = " ".join(fold(str(p)) for p in parts if p)
    extra = " ".join(sorted(translations(base)))
    return f"{base} | {extra}".strip()


def query_terms(query):
    """For each query word: the list of alternatives any of which must appear in search_text."""
    terms = []
    for w in words(query):
        w = w.strip(".-/")
        if not w or w in STOPWORDS:
            continue
        alts = {w, stem(w)}
        for en, lv_list in GLOSSARY.items():
            for v in [en] + lv_list:
                v_first = v.split()[0]
                if stem(w).startswith(v_first[: max(4, len(v_first) - 1)]) or v_first.startswith(stem(w)):
                    if len(stem(w)) >= 3:
                        alts.update([en] + lv_list)
        terms.append(sorted(a for a in alts if a))
    return terms
