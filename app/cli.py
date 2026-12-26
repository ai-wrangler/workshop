"""Server-side commands. Run inside the container, for example:

    docker compose exec app python -m app.cli set-password
    docker compose exec app python -m app.cli benchmark [models_csv] [job_ids_csv]
"""
import getpass
import json
import sys

from . import auth, config, db, intake, vision

DEFAULT_BENCHMARK_MODELS = [
    "qwen/qwen4-35b-a3b",
    "google/gemini-4-hydrogen",
    "qwen/qwen4-max",
]


def _benchmark(args):
    models = [m.strip() for m in args[0].split(",") if m.strip()] if len(args) >= 1 and args[0].strip() else DEFAULT_BENCHMARK_MODELS
    if len(args) >= 2 and args[1].strip():
        ids = [int(x.strip()) for x in args[1].split(",") if x.strip().isdigit()]
        jobs = db.all_("SELECT * FROM intake_jobs WHERE id = ANY(%s) ORDER BY id ASC", (ids,))
    else:
        jobs = list(reversed(db.all_("SELECT * FROM intake_jobs ORDER BY id DESC LIMIT 12")))
    if not jobs:
        print("No intake jobs found to benchmark.")
        return 1
    report = {"models": models, "jobs": []}
    for job in jobs:
        jphotos = intake.job_photos(job["id"])
        photo = jphotos[0]
        entry = {"job_id": job["id"], "photo_uid": photo["uid"], "photos": len(jphotos), "note": job["note"], "results": {}}
        p_tag = f", {len(jphotos)} photos" if len(jphotos) > 1 else ""
        print(f"\n=== Photo job #{job['id']} ({photo['original_name'] or photo['uid']}{p_tag}) note={job['note']!r} ===")
        for model in models:
            if job["model"] == model and job["result"]:
                res = dict(job["result"])
                cost_eur = float(job["cost_eur"] or 0)
                reused = True
            else:
                reused = False
                try:
                    res = vision.analyse(jphotos, model, job_id=None, note=job["note"], second_look=True, opencv=True, purpose="test")
                    cost_eur = float(res.get("cost_eur") or 0)
                except Exception as e:
                    entry["results"][model] = {"error": str(e)}
                    print(f"  {model}: ERROR {e}")
                    continue
            items_summary = []
            for it in res.get("items") or []:
                counts = it.get("counts") or {}
                items_summary.append({
                    "name": it.get("name"), "strategy": it.get("strategy"),
                    "quantity": it.get("quantity"), "low": it.get("low"), "high": it.get("high"),
                    "unit": it.get("unit"), "counts": counts, "reasoning": it.get("reasoning"),
                    "second_look_reasoning": it.get("second_look_reasoning"),
                    "disagreement": it.get("disagreement"),
                })
            entry["results"][model] = {
                "reused": reused, "cost_eur": round(cost_eur, 5), "seconds": res.get("seconds"),
                "second_looks": res.get("second_looks"), "items": items_summary,
            }
            tag = " (reused)" if reused else ""
            print(f"  {model}{tag}: {cost_eur:.4f} EUR, {res.get('seconds')}s")
            for it in items_summary:
                rng = f"{it['low']}-{it['high']}" if it["low"] is not None else "-"
                cv = it["counts"].get("opencv")
                cv_s = f" | OpenCV={cv}" if cv is not None else ""
                print(f"    - {it['name']}: qty={it['quantity']} {it['unit']} (range {rng}{cv_s}) [{it['strategy']}]")
                if it["reasoning"]:
                    print(f"      {it['reasoning']}")
        report["jobs"].append(entry)
    config.STATUS_DIR.mkdir(parents=True, exist_ok=True)
    out = config.STATUS_DIR / "benchmark.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved full benchmark report to {out}")
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        print("Commands: set-password, end-sessions, benchmark")
        return 0
    db.pool.open(wait=True, timeout=30)
    db.migrate()
    cmd = argv[0]
    if cmd == "set-password":
        first = getpass.getpass("New Workshop password (at least 10 characters): ")
        again = getpass.getpass("Same password again: ")
        if first != again:
            print("The two passwords differ. Nothing changed.")
            return 1
        try:
            auth.set_password(first)
        except ValueError as e:
            print(e)
            return 1
        print("Password set.")
        return 0
    if cmd == "end-sessions":
        auth.end_all_sessions()
        print("All browser sessions are signed out.")
        return 0
    if cmd == "benchmark":
        return _benchmark(argv[1:])
    print(f"Unknown command {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
