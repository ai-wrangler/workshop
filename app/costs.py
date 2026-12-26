"""AI cost tracking for photo analysis: per call, per photo, per month, with a monthly limit in EUR."""
import logging
import re
from datetime import datetime
from decimal import Decimal

import httpx

from . import config, db

log = logging.getLogger("uvicorn.error")

# Shown as suggestions in Settings. Prices: USD per million tokens (input / output), OpenRouter, 25 Dec 2026.
SUGGESTED_MODELS = [
    {"id": "qwen/qwen4-35b-a3b", "note": "default; fast and very cheap", "price": "0.02 / 0.15"},
    {"id": "qwen/qwen4-max", "note": "larger Qwen4 vision model", "price": "1.43 / 4.28"},
    {"id": "google/gemini-4-hydrogen", "note": "good at pointing to objects", "price": "1.50 / 7.50"},
    {"id": "anthropic/claude-sonnet-5.6", "note": "careful reading of labels", "price": "2.00 / 10.00"},
]

SUGGESTED_VOICE_MODELS = [
    {"id": "google/gemini-3.8-flash", "note": "default; accurate English & Latvian speech", "price": "0.82 / 4.12"},
    {"id": "qwen/qwen3.8-omni-flash", "note": "very cheap audio model", "price": "0.15 / 0.47"},
    {"id": "google/gemini-4-hydrogen", "note": "larger multimodal model", "price": "1.50 / 7.50"},
]


def usd_to_eur():
    return Decimal(str(db.get_setting("usd_to_eur") or 0.92))


def refresh_rate():
    """ECB reference rate, once a day. Keeps the previous value if the ECB cannot be reached."""
    try:
        last = db.get_setting("usd_to_eur_date")
        today = datetime.now(config.TZ).date().isoformat()
        if last == today:
            return
        r = httpx.get("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml", timeout=10)
        m = re.search(r"currency='USD' rate='([0-9.]+)'", r.text)
        if m:
            db.set_setting("usd_to_eur", round(1 / float(m.group(1)), 5))
            db.set_setting("usd_to_eur_date", today)
    except Exception as e:                                   # the rate is a nicety, never a blocker
        log.warning("ECB rate not refreshed: %s", e)


def record(job_id, purpose, model, input_tokens, output_tokens, cost_usd):
    cost_usd = Decimal(str(cost_usd or 0))
    cost_eur = (cost_usd * usd_to_eur()).quantize(Decimal("0.00001"))
    with db.tx() as cur:
        cur.execute("INSERT INTO ai_usage (job_id, purpose, model, input_tokens, output_tokens, cost_usd, cost_eur) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s)", (job_id, purpose, model, input_tokens or 0, output_tokens or 0,
                                                      cost_usd, cost_eur))
        if job_id:
            cur.execute("UPDATE intake_jobs SET cost_usd = cost_usd + %s, cost_eur = cost_eur + %s WHERE id = %s",
                        (cost_usd, cost_eur, job_id))
    return cost_eur


def month_spent_eur():
    row = db.one("SELECT COALESCE(sum(cost_eur), 0) AS s FROM ai_usage WHERE at >= date_trunc('month', now() AT TIME ZONE 'Europe/Riga') AT TIME ZONE 'Europe/Riga'")
    return Decimal(row["s"])


def budget_left_eur():
    return Decimal(str(db.get_setting("monthly_limit_eur") or 0)) - month_spent_eur()


def usage_summary():
    month = db.one(
        "SELECT COALESCE(sum(cost_eur),0) AS eur, count(DISTINCT job_id) AS photos, count(*) AS calls "
        "FROM ai_usage WHERE at >= date_trunc('month', now() AT TIME ZONE 'Europe/Riga') AT TIME ZONE 'Europe/Riga'")
    per_photo = db.one(
        "SELECT avg(cost_eur) AS avg, max(cost_eur) AS max FROM intake_jobs WHERE analysed_at > now() - interval '30 days' AND cost_eur > 0")
    models = db.all_(
        "SELECT model, count(DISTINCT job_id) AS photos, sum(cost_eur) AS eur, avg(cost_eur) AS avg_call "
        "FROM ai_usage WHERE at > now() - interval '30 days' GROUP BY model ORDER BY sum(cost_eur) DESC")
    history = db.all_(
        "SELECT to_char(date_trunc('month', at AT TIME ZONE 'Europe/Riga'), 'YYYY-MM') AS month, sum(cost_eur) AS eur, "
        "count(DISTINCT job_id) AS photos FROM ai_usage GROUP BY 1 ORDER BY 1 DESC LIMIT 12")
    limit = Decimal(str(db.get_setting("monthly_limit_eur") or 0))
    return {"month_eur": Decimal(month["eur"]), "month_photos": month["photos"], "month_calls": month["calls"],
            "limit_eur": limit, "left_eur": limit - Decimal(month["eur"]),
            "avg_per_photo_eur": per_photo["avg"], "max_per_photo_eur": per_photo["max"],
            "models": models, "history": history, "rate": usd_to_eur()}
