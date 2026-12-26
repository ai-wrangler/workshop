"""Web pages for stock, projects, locations, history, settings, sign-in and OAuth consent."""
import io
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlparse

import anyio
import jinja2
from fastapi import Form, Request, UploadFile, File
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from . import auth, config, costs, db, export, oauth, photos, stock, voice
from .stock import StockError, num

templates = Jinja2Templates(directory=config.ROOT / "templates")
T = templates.env
T.globals.update(CATEGORIES=config.CATEGORIES, UNITS=config.UNITS, QTY_METHODS=config.QTY_METHODS,
                 KINDS=config.KINDS, CONDITIONS=config.CONDITIONS, ALLOCATION_STATUSES=config.ALLOCATION_STATUSES,
                 SPEC_SOURCES=config.SPEC_SOURCES, PUBLIC_URL=config.PUBLIC_URL, MCP_URL=config.MCP_URL)


def f_num(v):
    if v is None or v == "" or isinstance(v, jinja2.Undefined):
        return ""
    try:
        n = num(v)
    except ArithmeticError:
        return str(v)
    return "" if n is None else (f"{n:g}" if isinstance(n, float) else str(n))


def f_when(v):
    if not v:
        return ""
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    if isinstance(v, datetime):
        v = v.astimezone(config.TZ)
        today = datetime.now(config.TZ).date()
        if v.date() == today:
            return f"today {v:%H:%M}"
        if v.date() == today - timedelta(days=1):
            return f"yesterday {v:%H:%M}"
        return f"{v:%d.%m.%Y %H:%M}"
    return f"{v:%d.%m.%Y}"


def f_actor(a):
    if a == "me":
        return "me"
    if a == "photo":
        return "photo analysis"
    if a and a.startswith("ai:"):
        return a[3:] + " (AI)"
    return a


T.filters.update(num=f_num, when=f_when, actor=f_actor)


def page(request, name, status=200, **ctx):
    ctx.setdefault("nav", "")
    ctx["pending_reviews"] = db.one("SELECT count(*) AS n FROM intake_jobs WHERE status IN ('ready')")["n"]
    ctx["flash"] = request.session.pop("flash", None)
    return templates.TemplateResponse(request, name, ctx, status)


def flash(request, text, kind="ok"):
    request.session["flash"] = {"text": text, "kind": kind}


def back(url):
    return RedirectResponse(url, 303)


def item_or_404(item_id):
    row = stock.get_item(item_id)
    if not row:
        raise HTTPException(404)
    return row


def form_to_item(form):
    """Item form fields -> stock fields. Specs come as spec_key_N / spec_val_N / spec_src_N."""
    data = {k: form.get(k, "") for k in ("name", "category", "kind", "part_number", "manufacturer", "contents",
                                         "condition", "location_note", "shop", "price", "price_note", "unit",
                                         "notes", "tare_grams", "unit_weight_g")}
    data["aliases"] = form.get("aliases", "")
    loc = form.get("location_id", "")
    new_code = (form.get("new_location") or "").strip()
    data["location"] = new_code or (int(loc) if loc else None)
    if not new_code and not loc:
        data["location_id"] = None
    for prefix, field in (("spec", "specs"), ("cap", "capabilities")):
        out = {}
        for i in range(40):
            k, v = form.get(f"{prefix}_key_{i}", "").strip(), form.get(f"{prefix}_val_{i}", "").strip()
            if k and v:
                out[k] = {"value": v, "source": form.get(f"{prefix}_src_{i}") or "user"}
        data[field] = out
    data["photo_missing"] = form.get("photo_missing") == "1"
    return data


def register(app):

    # ---------- sign-in ----------

    @app.get("/login")
    def login_page(request: Request, next: str = "/items"):
        if not auth.password_is_set():
            return page(request, "login.html", next=next, error="No password is set yet. Set it on the server "
                        "with: docker compose exec app python -m app.cli set-password")
        return page(request, "login.html", next=next, error=None)

    @app.post("/login")
    def login(request: Request, password: str = Form(""), next: str = Form("/items")):
        ip = request.client.host if request.client else "?"
        if auth.too_many_attempts(ip):
            return page(request, "login.html", 429, next=next, error="Too many wrong passwords. Wait 15 minutes.")
        ok = auth.check_password(password)
        auth.log_attempt(ip, ok)
        if not ok:
            return page(request, "login.html", 401, next=next, error="Wrong password.")
        request.session.clear()
        request.session["sid"] = auth.new_session(request.headers.get("user-agent", ""))
        target = next if next.startswith("/") and not next.startswith("//") else "/items"
        return back(target)

    @app.post("/logout")
    def logout(request: Request):
        auth.end_session(request.session.get("sid"))
        request.session.clear()
        return back("/login")

    # ---------- OAuth consent (the SDK's /authorize sends the browser here) ----------

    @app.get("/oauth/consent")
    def consent_page(request: Request, req: str = ""):
        row = oauth.pending_request(req)
        if not row:
            return page(request, "message.html", 400, title="This sign-in link has expired",
                        text="Go back to the app that asked for access and connect again.")
        info = row["info"]
        redirect = row["params"]["redirect_uri"]
        target = urlparse(redirect)
        callback_origin = f"{target.scheme}://{target.netloc}"
        resp = page(request, "consent.html", client_name=info.get("client_name") or "An app without a name",
                    client_uri=info.get("client_uri"), redirect_host=target.netloc, redirect_uri=redirect,
                    loopback=oauth.is_loopback(redirect), registered=row["created_at"], req=req)
        # Chrome applies form-action to the redirect that follows the form post, so the callback site
        # must be allowed here or the Allow button looks dead.
        resp.headers["Content-Security-Policy"] = f"{BASE_CSP()}; form-action 'self' {callback_origin}"
        return resp

    @app.post("/oauth/consent")
    def consent(request: Request, req: str = Form(""), decision: str = Form("")):
        url = oauth.approve(req) if decision == "allow" else oauth.deny(req)
        if not url:
            return page(request, "message.html", 400, title="This sign-in link has expired",
                        text="Go back to the app that asked for access and connect again.")
        return RedirectResponse(url, 303)

    # ---------- items ----------

    @app.get("/")
    def home():
        return back("/items")

    @app.get("/items")
    def items(request: Request, q: str = "", category: str = "", location: str = "", free: str = "",
              archived: str = "", page_no: int = 1):
        limit = 60
        rows, total = stock.search_items(q, category, location, only_free=bool(free), include_archived=bool(archived),
                                         limit=limit, offset=(max(page_no, 1) - 1) * limit,
                                         order="name" if q else "updated")
        return page(request, "items.html", nav="items", rows=rows, total=total, q=q, category=category,
                    location=location, free=free, archived=archived, page_no=page_no, limit=limit,
                    locations=stock.locations())

    @app.get("/items/new")
    def item_new(request: Request):
        blank = {"name": "", "aliases": [], "category": "components", "kind": "part", "unit": "pcs", "quantity": 1,
                 "qty_method": "counted", "condition": "good", "specs": {}, "capabilities": {}, "location_id": None}
        return page(request, "item_form.html", nav="items", item=blank, new=True, locations=stock.locations(), error=None)

    @app.post("/items/new")
    async def item_create(request: Request):
        form = await request.form()
        data = form_to_item(form)
        data.update(quantity=form.get("quantity") or 0, qty_method=form.get("qty_method") or "counted",
                    qty_low=form.get("qty_low") or None, qty_high=form.get("qty_high") or None,
                    photo_missing=False)
        try:
            item_id = await anyio.to_thread.run_sync(stock.create_item, data, "me")
        except StockError as e:
            return page(request, "item_form.html", 422, nav="items", item={**data, "aliases": data["aliases"].split(",")},
                        new=True, locations=stock.locations(), error=str(e))
        flash(request, "Item added.")
        return back(f"/items/{item_id}")

    @app.get("/items/{item_id}")
    def item_page(request: Request, item_id: int):
        row = item_or_404(item_id)
        return page(request, "item.html", nav="items", item=row, allocations=stock.item_allocations(item_id),
                    photos=stock.item_photos(item_id), history=stock.item_history(item_id, 50),
                    projects=[p for p in stock.projects() if p["status"] in ("planning", "building")])

    @app.get("/items/{item_id}/edit")
    def item_edit(request: Request, item_id: int):
        return page(request, "item_form.html", nav="items", item=item_or_404(item_id), new=False,
                    locations=stock.locations(), error=None)

    @app.post("/items/{item_id}/edit")
    async def item_save(request: Request, item_id: int):
        item_or_404(item_id)
        form = await request.form()
        data = form_to_item(form)
        data.pop("photo_missing", None)
        try:
            await anyio.to_thread.run_sync(stock.update_item, item_id, data, "me")
        except StockError as e:
            return page(request, "item_form.html", 422, nav="items", item={**item_or_404(item_id)}, new=False,
                        locations=stock.locations(), error=str(e))
        flash(request, "Saved.")
        return back(f"/items/{item_id}")

    @app.post("/items/{item_id}/quantity")
    def item_quantity(request: Request, item_id: int, mode: str = Form(...), amount: str = Form("0"),
                      method: str = Form(""), low: str = Form(""), high: str = Form(""), note: str = Form("")):
        try:
            stock.change_quantity(item_id, mode, amount, "me", method=method or None,
                                  low=low or None, high=high or None, note=note)
            flash(request, "Quantity updated.")
        except StockError as e:
            flash(request, str(e), "error")
        return back(f"/items/{item_id}")

    @app.post("/items/{item_id}/weigh")
    def item_weigh(request: Request, item_id: int, sample_count: str = Form(""), sample_grams: str = Form(""),
                   total_grams: str = Form(""), tare: str = Form("")):
        """Counting by weight: weigh N pieces, then all of them (minus the container)."""
        try:
            item = item_or_404(item_id)
            total = Decimal(total_grams.replace(",", ".")) - Decimal((tare or "0").replace(",", "."))
            if item["unit"] == "g":
                qty = total
                stock.update_item(item_id, {"tare_grams": tare or None}, "me")
            else:
                n, g = Decimal(sample_count), Decimal(sample_grams.replace(",", "."))
                if n <= 0 or g <= 0:
                    raise StockError("Weigh at least one piece.")
                unit_w = g / n
                qty = (total / unit_w).quantize(Decimal(1))
                stock.update_item(item_id, {"unit_weight_g": unit_w}, "me")
            stock.change_quantity(item_id, "set", qty, "me", method="weighed",
                                  note=f"weighed: {total_grams} g" + (f" minus {tare} g container" if tare else ""))
            flash(request, f"Counted by weight: {f_num(qty)} {item['unit']}.")
        except (StockError, ArithmeticError, ValueError) as e:
            flash(request, f"Could not count by weight: {e}", "error")
        return back(f"/items/{item_id}")

    @app.post("/items/{item_id}/archive")
    def item_archive(request: Request, item_id: int, reason: str = Form(""), restore: str = Form("")):
        try:
            stock.archive_item(item_id, "me", reason, archived=not restore)
            flash(request, "Restored." if restore else "Archived. It is hidden from the list but kept with its history.")
        except StockError as e:
            flash(request, str(e), "error")
        return back(f"/items/{item_id}")

    @app.post("/items/{item_id}/allocate")
    def item_allocate(request: Request, item_id: int, status: str = Form(...), quantity: str = Form("1"),
                      project_id: str = Form(""), note: str = Form("")):
        try:
            stock.allocate(item_id, status, quantity, "me", project_id=int(project_id) if project_id else None, note=note)
            flash(request, "Saved.")
        except (StockError, ArithmeticError) as e:
            flash(request, str(e), "error")
        return back(f"/items/{item_id}")

    @app.post("/allocations/{allocation_id}/close")
    def allocation_close(request: Request, allocation_id: int, status: str = Form(...), quantity: str = Form(""),
                         back_to: str = Form("/items")):
        try:
            stock.close_allocation(allocation_id, status, "me", quantity=quantity or None)
            flash(request, "Saved.")
        except (StockError, ArithmeticError) as e:
            flash(request, str(e), "error")
        return back(back_to if back_to.startswith("/") else "/items")

    @app.get("/items/{item_id}/photo")
    def item_photo_page(request: Request, item_id: int):
        return page(request, "item_photo.html", nav="items", item=item_or_404(item_id))

    @app.post("/items/{item_id}/photo")
    async def item_photo_upload(request: Request, item_id: int, file: UploadFile = File(...)):
        item_or_404(item_id)
        data = await file.read()
        try:
            p = await anyio.to_thread.run_sync(photos.save_upload, data, file.filename or "")
        except photos.PhotoError as e:
            return JSONResponse({"error": str(e)}, 422)
        await anyio.to_thread.run_sync(lambda: photos.attach(item_id, p["id"], primary=None))
        with db.tx() as cur:
            stock.record(cur, "me", "item", item_id, "photo", f"Added a photo", None, {"photo": p["uid"]}, item_id=item_id)
        if request.headers.get("accept", "").startswith("application/json"):
            return {"ok": True, "uid": p["uid"], "item_url": f"/items/{item_id}"}
        return back(f"/items/{item_id}")

    @app.get("/photos/voice/{uid}.mp3")
    def voice_file(uid: str):
        vn = voice.get_voice_note(uid=uid)
        if not vn:
            raise HTTPException(404)
        p = voice.voice_path(vn)
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="audio/mpeg")

    @app.get("/photos/{uid}/{size}.jpg")
    def photo_file(uid: str, size: str):
        if size not in ("thumb", "medium", "large", "original"):
            raise HTTPException(404)
        p = photos.get_photo(uid)
        if not p:
            raise HTTPException(404)
        return FileResponse(photos.variant_path(p, size), media_type="image/jpeg")

    # ---------- history ----------

    @app.get("/history")
    def history(request: Request, who: str = ""):
        return page(request, "history.html", nav="more", rows=stock.recent_history(200, who or None), who=who)

    @app.post("/history/{history_id}/undo")
    def history_undo(request: Request, history_id: int, back_to: str = Form("/history")):
        try:
            stock.undo(history_id, "me")
            flash(request, "Undone.")
        except StockError as e:
            flash(request, str(e), "error")
        return back(back_to if back_to.startswith("/") else "/history")

    # ---------- locations ----------

    @app.get("/locations")
    def locations_page(request: Request):
        return page(request, "locations.html", nav="more", rows=stock.locations(include_archived=True), error=None)

    @app.post("/locations")
    def location_create(request: Request, code: str = Form(""), room: str = Form(""), note: str = Form("")):
        try:
            stock.create_location(code, "me", room=room, note=note)
            flash(request, f"Location {code.upper()} created.")
        except StockError as e:
            flash(request, str(e), "error")
        return back("/locations")

    @app.get("/l/{code}")
    def location_page(request: Request, code: str):
        loc = stock.get_location(code=code)
        if not loc:
            raise HTTPException(404)
        rows, total = stock.search_items(location=loc["code"], limit=500)
        rows = [r for r in rows if r["location_id"] == loc["id"]]
        return page(request, "location.html", nav="items", loc=loc, rows=rows)

    # ---------- projects ----------

    @app.get("/projects")
    def projects_page(request: Request, archived: str = ""):
        return page(request, "projects.html", nav="projects", rows=stock.projects(bool(archived)), archived=archived)

    @app.post("/projects")
    def project_create(request: Request, name: str = Form(""), description: str = Form("")):
        try:
            p = stock.create_project(name, "me", description)
        except StockError as e:
            flash(request, str(e), "error")
            return back("/projects")
        return back(f"/projects/{p['id']}")

    @app.get("/projects/{project_id}")
    def project_page(request: Request, project_id: int):
        p = stock.get_project(project_id)
        if not p:
            raise HTTPException(404)
        return page(request, "project.html", nav="projects", p=p)

    @app.post("/projects/{project_id}")
    def project_update(request: Request, project_id: int, status: str = Form(""), notes: str = Form(None),
                       description: str = Form(None)):
        fields = {k: v for k, v in {"status": status or None, "notes": notes, "description": description}.items() if v is not None}
        try:
            stock.update_project(project_id, fields, "me")
            flash(request, "Saved.")
        except StockError as e:
            flash(request, str(e), "error")
        return back(f"/projects/{project_id}")

    # ---------- settings, keys, connected apps ----------

    @app.get("/more")
    def more(request: Request):
        return page(request, "more.html", nav="more")

    @app.get("/settings")
    def settings_page(request: Request, new_key: str = ""):
        status_file = config.STATUS_DIR / "backup.json"
        backup = None
        if status_file.exists():
            import json
            try:
                backup = json.loads(status_file.read_text())
            except ValueError:
                backup = None
        return page(request, "settings.html", nav="more", s=db.all_settings(), usage=costs.usage_summary(),
                    keys=auth.keys(), apps=oauth.connected_apps(), sessions=auth.sessions(),
                    current_sid=request.session.get("sid"), new_key=request.session.pop("new_key", None),
                    backup=backup, key_set=bool(config.OPENROUTER_API_KEY), models=costs.SUGGESTED_MODELS,
                    voice_models=costs.SUGGESTED_VOICE_MODELS)

    @app.post("/settings")
    def settings_save(request: Request, vision_model: str = Form(...), monthly_limit_eur: str = Form(...),
                      voice_model: str = Form(""), second_look: str = Form(""), opencv_count: str = Form(""),
                      stale_days: str = Form("365")):
        try:
            limit = float(monthly_limit_eur.replace(",", "."))
            if limit < 0:
                raise ValueError
            db.set_setting("vision_model", vision_model.strip()[:120])
            if voice_model.strip():
                db.set_setting("voice_model", voice_model.strip()[:120])
            db.set_setting("monthly_limit_eur", limit)
            db.set_setting("second_look", bool(second_look))
            db.set_setting("opencv_count", bool(opencv_count))
            db.set_setting("stale_days", max(30, int(stale_days)))
            if limit > costs.month_spent_eur():
                with db.tx() as cur:
                    cur.execute("UPDATE intake_jobs SET status = 'queued' WHERE status = 'paused_budget'")
            flash(request, "Settings saved.")
        except ValueError:
            flash(request, "The limit must be a number of euros.", "error")
        return back("/settings")

    @app.post("/keys")
    def key_create(request: Request, name: str = Form("")):
        _, token = auth.create_key(name)
        request.session["new_key"] = token
        return back("/settings#keys")

    @app.post("/keys/{key_id}/revoke")
    def key_revoke(request: Request, key_id: int):
        auth.revoke_key(key_id)
        flash(request, "Key revoked. It stops working immediately.")
        return back("/settings#keys")

    @app.post("/apps/{client_id}/revoke")
    def app_revoke(request: Request, client_id: str):
        oauth.revoke_client(client_id)
        flash(request, "Access removed. The app must connect again and ask you.")
        return back("/settings#apps")

    @app.post("/sessions/end-others")
    def sessions_end(request: Request):
        auth.end_all_sessions(request.session.get("sid"))
        flash(request, "Signed out on all other devices.")
        return back("/settings#sessions")

    @app.get("/connect")
    def connect_page(request: Request):
        return page(request, "connect.html", nav="more")

    @app.get("/export.xlsx")
    def export_xlsx():
        data = export.workbook_bytes()
        name = f"workshop-{date.today().isoformat()}.xlsx"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ---------- small JSON API for the pages' scripts ----------

    @app.get("/api/items/search")
    def api_search(q: str = "", limit: int = 10):
        rows, _ = stock.search_items(q, limit=min(limit, 30))
        return [{"id": r["id"], "name": r["name"], "unit": r["unit"], "quantity": num(r["quantity"]),
                 "free": num(r["free"]), "location": r["location"]} for r in rows]


def BASE_CSP():
    from .main import BASE_CSP as csp
    return csp
