"""Adding by photo: upload page, the review list and the review screen."""
import anyio
from fastapi import File, Form, Request, UploadFile
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, RedirectResponse

from . import config, costs, db, intake, photos, stock, voice
from .stock import StockError
from .web import back, flash, page

PALETTE = ["#0f766e", "#b45309", "#7c3aed", "#be123c", "#1d4ed8", "#4d7c0f", "#a21caf", "#0e7490", "#c2410c", "#334155"]


def apply_form(cid, form):
    """Review card fields -> candidate data."""
    changes = {}
    for key in ("name", "unit", "method", "category", "kind", "part_number", "contents", "location_note", "notes"):
        if key in form:
            changes[key] = (form.get(key) or "").strip()
    for key in ("quantity", "low", "high"):
        if key in form:
            raw = (form.get(key) or "").replace(",", ".").strip()
            try:
                changes[key] = float(raw) if raw else None
                if changes[key] is not None and changes[key] == int(changes[key]):
                    changes[key] = int(changes[key])
            except ValueError:
                raise StockError(f"{key} must be a number.")
    if "other_names" in form:
        changes["other_names"] = [n.strip() for n in form.get("other_names", "").split(",") if n.strip()]
    if "location_id" in form:
        changes["location_id"] = int(form["location_id"]) if form.get("location_id") else None
    if form.get("new_location"):
        changes["new_location"] = form["new_location"].strip().upper()
    if form.get("pack_opened") in ("yes", "no"):
        changes["pack_opened"] = form["pack_opened"] == "yes"
    choice = form.get("choice", "")
    if choice == "new":
        changes["mode"], changes["target_item_id"] = "new_item", None
    elif choice.startswith(("add:", "recount:")):
        mode, target = choice.split(":", 1)
        changes["mode"] = "add_stock" if mode == "add" else "recount"
        changes["target_item_id"] = int(target)
    elif choice.startswith("other:"):
        target = form.get("other_item", "").strip()
        if not target.isdigit():
            raise StockError("Pick the existing item first.")
        changes["mode"] = "add_stock" if choice == "other:add" else "recount"
        changes["target_item_id"] = int(target)
    return intake.update_candidate(cid, changes)


def register(app):

    @app.get("/add")
    def add_page(request: Request):
        return page(request, "add.html", nav="add", jobs=intake.jobs(limit=12), usage=costs.usage_summary(),
                    key_set=bool(config.OPENROUTER_API_KEY))

    @app.post("/api/voice-note")
    async def upload_voice_note(file: UploadFile = File(...)):
        data = await file.read()
        try:
            vn = await anyio.to_thread.run_sync(voice.save_voice_note, data)
        except voice.VoiceError as e:
            return JSONResponse({"error": str(e)}, 422)
        return {
            "ok": True,
            "voice_note_id": vn["id"],
            "uid": vn["uid"],
            "audio_url": f"/photos/voice/{vn['uid']}.mp3",
            "transcript": vn["transcript"],
            "duration_s": float(vn["duration_s"] or 0),
            "cost_eur": float(vn["cost_eur"] or 0),
        }

    @app.post("/api/intake")
    async def upload(
        files: list[UploadFile] = File(default=[]),
        file: UploadFile | None = File(default=None),
        note: str = Form(""),
        voice_note_id: str = Form(""),
    ):
        incoming = list(files) + ([file] if file is not None else [])
        if not incoming:
            return JSONResponse({"error": "No photo received."}, 422)
        if len(incoming) > 8:
            return JSONResponse({"error": "Attach at most 8 photos to one item."}, 422)
        saved = []
        for uf in incoming:
            data = await uf.read()
            try:
                p = await anyio.to_thread.run_sync(photos.save_upload, data, uf.filename or "")
            except photos.PhotoError as e:
                return JSONResponse({"error": str(e)}, 422)
            saved.append(p)
        vn_id = int(voice_note_id) if voice_note_id.strip().isdigit() else None
        job = await anyio.to_thread.run_sync(intake.create_job, [p["id"] for p in saved], note, vn_id)
        return {"ok": True, "job_id": job["id"], "photos": len(saved), "thumb": f"/photos/{saved[0]['uid']}/thumb.jpg"}

    @app.get("/api/intake/status")
    def intake_status():
        counts = {r["status"]: r["n"] for r in db.all_("SELECT status, count(*) AS n FROM intake_jobs GROUP BY status")}
        return {"counts": counts, "jobs": [{"id": j["id"], "status": j["status"], "thumb": f"/photos/{j['uid']}/thumb.jpg",
                                            "photos": j["n_photos"], "items": j["n_items"], "pending": j["n_pending"], "error": j["error"]}
                                           for j in intake.jobs(limit=40)]}

    @app.get("/review")
    def review_list(request: Request):
        rows = intake.jobs(limit=300)
        groups = {
            "ready": [j for j in rows if j["status"] == "ready"],
            "working": [j for j in rows if j["status"] in ("queued", "analysing")],
            "problem": [j for j in rows if j["status"] in ("failed", "paused_budget")],
            "done": [j for j in rows if j["status"] in ("done", "discarded")][:30],
        }
        return page(request, "review_list.html", nav="review", groups=groups)

    @app.get("/review/{job_id}")
    def review_job(request: Request, job_id: int):
        job = intake.get_job(job_id)
        if not job:
            raise HTTPException(404)
        nxt = db.one("SELECT id FROM intake_jobs WHERE status = 'ready' AND id <> %s ORDER BY id LIMIT 1", (job_id,))
        return page(request, "review.html", nav="review", job=job, palette=PALETTE, locations=stock.locations(),
                    next_job=nxt["id"] if nxt else None)

    def _done(request, cid, msg=None, kind="ok"):
        c = intake.get_candidate(cid)
        if msg:
            flash(request, msg, kind)
        return back(f"/review/{c['job_id']}#c{cid}" if c else "/review")

    @app.post("/review/candidates/{cid}/accept")
    async def accept(request: Request, cid: int):
        form = await request.form()
        try:
            await anyio.to_thread.run_sync(apply_form, cid, dict(form))
            item_id = await anyio.to_thread.run_sync(intake.accept_candidate, cid)
            item = stock.get_item(item_id)
            return _done(request, cid, f"In stock: {item['name']}, now {item['quantity']:g} {item['unit']}.")
        except StockError as e:
            return _done(request, cid, str(e), "error")

    @app.post("/review/candidates/{cid}/save")
    async def save(request: Request, cid: int):
        form = await request.form()
        try:
            await anyio.to_thread.run_sync(apply_form, cid, dict(form))
            if "name" in form:
                await anyio.to_thread.run_sync(intake.refresh_matches, cid)
            return _done(request, cid, "Saved.")
        except StockError as e:
            return _done(request, cid, str(e), "error")

    @app.post("/review/candidates/{cid}/reject")
    def reject(request: Request, cid: int):
        intake.reject_candidate(cid)
        return _done(request, cid, "Skipped. It was not added.")

    @app.post("/review/candidates/{cid}/split")
    async def split(request: Request, cid: int):
        form = await request.form()
        try:
            new_id = intake.split_candidate(cid, (form.get("split_qty") or "0").replace(",", "."))
            return _done(request, new_id, "Split into two. Rename the new one.")
        except (StockError, ArithmeticError) as e:
            return _done(request, cid, str(e) or "Enter how many to split off.", "error")

    @app.post("/review/candidates/{cid}/merge")
    async def merge(request: Request, cid: int):
        form = await request.form()
        other = form.get("merge_with", "")
        try:
            if not other.isdigit():
                raise StockError("Pick which one to merge with.")
            intake.merge_candidates(int(other), cid)
            return _done(request, int(other), "Merged.")
        except StockError as e:
            return _done(request, cid, str(e), "error")

    @app.post("/review/{job_id}/add")
    def add_candidate(request: Request, job_id: int):
        cid = intake.add_manual_candidate(job_id)
        return back(f"/review/{job_id}#c{cid}")

    @app.post("/review/{job_id}/discard")
    def discard(request: Request, job_id: int):
        intake.discard_job(job_id)
        flash(request, "Photo discarded. Nothing from it was added.")
        return back("/review")

    @app.post("/review/{job_id}/retry")
    def retry(request: Request, job_id: int):
        intake.retry_job(job_id)
        flash(request, "Queued for a new analysis.")
        return back("/review")

    @app.post("/review/{job_id}/note")
    def update_job_note(request: Request, job_id: int, note: str = Form(""), voice_note_id: str = Form(""),
                        reanalyse: str = Form("")):
        if not intake.get_job(job_id):
            raise HTTPException(404)
        vn_id = int(voice_note_id) if voice_note_id.strip().isdigit() else None
        intake.set_job_note(job_id, note.strip()[:500], vn_id, reanalyse=bool(reanalyse))
        flash(request, "Queued for a new analysis with your note." if reanalyse else "Note saved.")
        return back("/review" if reanalyse else f"/review/{job_id}")

    @app.post("/review/{job_id}/add-photo")
    async def add_job_photo(
        request: Request,
        job_id: int,
        files: list[UploadFile] = File(default=[]),
        file: UploadFile | None = File(default=None),
    ):
        if not intake.get_job(job_id):
            raise HTTPException(404)
        incoming = list(files) + ([file] if file is not None else [])
        if not incoming:
            return JSONResponse({"error": "No photo received."}, 422)
        saved = []
        for uf in incoming:
            data = await uf.read()
            try:
                p = await anyio.to_thread.run_sync(photos.save_upload, data, uf.filename or "")
            except photos.PhotoError as e:
                return JSONResponse({"error": str(e)}, 422)
            saved.append(p)
        try:
            await anyio.to_thread.run_sync(intake.add_photos_to_job, job_id, [p["id"] for p in saved], True)
        except StockError as e:
            return JSONResponse({"error": str(e)}, 422)
        if request.headers.get("accept", "").startswith("application/json"):
            return {"ok": True, "job_id": job_id, "added": len(saved), "review_url": f"/review/{job_id}"}
        flash(request, "Added photo(s) and queued a combined analysis.")
        return back(f"/review/{job_id}")
