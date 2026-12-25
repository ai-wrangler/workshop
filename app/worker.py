"""Background photo analysis: two threads take queued jobs one by one, so I can keep taking photos."""
import logging
import threading
import time

from . import config, costs, db, intake, photos, vision

log = logging.getLogger("uvicorn.error")
_stop = threading.Event()
_threads = []
THREADS = 2


def _claim():
    with db.tx() as cur:
        return cur.execute(
            "UPDATE intake_jobs SET status = 'analysing', attempts = attempts + 1 WHERE id = ("
            "  SELECT id FROM intake_jobs WHERE status = 'queued' ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1"
            ") RETURNING *").fetchone()


def process(job):
    if costs.budget_left_eur() <= 0:
        with db.tx() as cur:
            cur.execute("UPDATE intake_jobs SET status = 'paused_budget', error = %s WHERE id = %s",
                        ("The monthly AI limit is reached. Raise it in Settings to continue.", job["id"]))
        return
    photo = db.one("SELECT * FROM photos WHERE id = %s", (job["photo_id"],))
    model = db.get_setting("vision_model")
    started = time.time()
    try:
        result = vision.analyse(photo, model, job_id=job["id"], note=job["note"],
                                second_look=bool(db.get_setting("second_look")),
                                opencv=bool(db.get_setting("opencv_count")))
        intake.save_result(job["id"], result, round(time.time() - started, 1))
    except Exception as e:                                  # shown on the review list with a Retry button
        log.exception("photo job %s failed", job["id"])
        status = "queued" if job["attempts"] < 2 and not isinstance(e, vision.VisionError) else "failed"
        with db.tx() as cur:
            cur.execute("UPDATE intake_jobs SET status = %s, error = %s WHERE id = %s", (status, str(e)[:500], job["id"]))


def _loop():
    while not _stop.is_set():
        try:
            job = _claim()
            if job:
                process(job)
                continue
        except Exception:
            log.exception("photo worker")
        _stop.wait(3)


def _housekeeping():
    while not _stop.is_set():
        try:
            costs.refresh_rate()
        except Exception:
            log.exception("housekeeping")
        _stop.wait(3600)


def start():
    if config.DISABLE_WORKER:
        return
    with db.tx() as cur:                                     # jobs cut off by a restart start again
        cur.execute("UPDATE intake_jobs SET status = 'queued' WHERE status = 'analysing'")
    _stop.clear()
    for i in range(THREADS):
        t = threading.Thread(target=_loop, name=f"photo-worker-{i}", daemon=True)
        t.start()
        _threads.append(t)
    threading.Thread(target=_housekeeping, name="housekeeping", daemon=True).start()


def stop():
    _stop.set()
