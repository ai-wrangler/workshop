"""Settings from the environment. Secrets live only in /opt/workshop/.env on the server."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
PHOTO_DIR = DATA_DIR / "photos"
STATUS_DIR = DATA_DIR / "status"          # backup status written by the host backup script

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://workshop:workshop@localhost:5432/workshop")
SECRET_KEY = os.getenv("SECRET_KEY", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
MCP_URL = f"{PUBLIC_URL}/mcp"
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
TESTING = os.getenv("WORKSHOP_TESTING") == "1"
DISABLE_WORKER = os.getenv("WORKSHOP_DISABLE_WORKER") == "1" or TESTING

TZ = ZoneInfo("Europe/Riga")
CURRENCY = "EUR"

# Defaults for settings that I can change in the app (stored in the settings table).
DEFAULT_SETTINGS = {
    "vision_model": "qwen/qwen4-35b-a3b",
    "voice_model": "google/gemini-3.8-flash",
    "monthly_limit_eur": 20,
    "usd_to_eur": 0.92,            # replaced daily by the ECB rate when reachable
    "second_look": True,           # re-check crops from the full-size original
    "opencv_count": True,
    "stale_days": 365,             # numbers older than this are treated as uncertain
}

UNITS = {"pcs": "pieces", "m": "metres", "g": "grams", "ml": "millilitres"}
QTY_METHODS = {
    "counted": "counted",
    "label": "read from label",
    "weighed": "weighed",
    "estimated": "estimated",
    "told": "told by me",
}
CATEGORIES = {
    "components": "Electronic components",
    "boards": "Boards & modules",
    "sensors": "Sensors",
    "displays": "Displays",
    "cables": "Cables & connectors",
    "power": "Batteries & power",
    "rf": "Antennas & RF",
    "tools": "Tools",
    "machines": "Machines",
    "measuring": "Measuring equipment",
    "fasteners": "Fasteners",
    "materials": "Raw materials",
    "supplies": "Supplies (filament, solder, glue, tape)",
    "other": "Other",
}
KINDS = {"part": "part", "lot": "mixed lot", "tool": "tool", "machine": "machine", "supply": "supply"}
CONDITIONS = {"new": "new", "good": "good", "used": "used", "worn": "worn",
              "needs_repair": "needs repair", "broken": "broken"}
ALLOCATION_STATUSES = {"reserved": "reserved", "built_in": "built in", "lent": "lent out", "broken": "broken"}
SPEC_SOURCES = {
    "read": "read from the part",
    "label": "read from the label or bag",
    "user": "entered by me",
    "general_knowledge": "from general knowledge, not read from the part",
}
