"""Workshop: the web app and the MCP connector in one service."""
import logging
import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse

from . import auth, config, db, oauth, worker
from .mcp_server import mcp, mcp_app

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app):
    db.pool.open(wait=True, timeout=60)
    db.migrate()
    worker.start()
    async with mcp.session_manager.run():
        yield
    worker.stop()
    db.pool.close()


app = FastAPI(title="Workshop", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

# MCP routes: /mcp, OAuth endpoints (/authorize, /token, /register, /revoke) and the metadata documents.
app.router.routes.extend(mcp_app.routes)

# The MCP app's own middleware (bearer token -> request.user, auth context) must run here too, or every
# valid token is refused with 401 once the routes are moved into this app. Starlette runs the first entry of
# user_middleware outermost, so they are inserted in the same order at the front.
app.user_middleware[0:0] = list(mcp_app.user_middleware)

app.mount("/static", StaticFiles(directory=config.ROOT / "static"), name="static")

# ---------- sign-in gate for everything that is not the connector or OAuth ----------

PUBLIC_PREFIXES = ("/static/", "/.well-known/")
PUBLIC_PATHS = {"/login", "/health", "/authorize", "/token", "/register", "/revoke", "/mcp", "/favicon.ico",
                "/manifest.webmanifest", "/robots.txt"}
MACHINE_PATHS = {"/token", "/register", "/revoke", "/mcp"}       # called by apps, not browser forms


def is_public(path):
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


class SignInGate:
    """Every page, photo and API call needs a signed-in session. Unknown visitors get a redirect to /login
    (or a bare 401 for API/photo URLs) and learn nothing else. Also refuses cross-site form posts."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        method = scope["method"]
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        if method not in ("GET", "HEAD", "OPTIONS") and path not in MACHINE_PATHS and not path.startswith("/.well-known/"):
            origin = headers.get("origin") or headers.get("referer") or ""
            if origin and urlparse(origin).netloc not in (urlparse(config.PUBLIC_URL).netloc, headers.get("host", "")):
                return await PlainTextResponse("Cross-site request refused.", 403)(scope, receive, send)
        if is_public(path):
            return await self.app(scope, receive, send)
        session = scope.get("session") or {}
        import anyio
        ok = await anyio.to_thread.run_sync(auth.session_valid, session.get("sid"))
        if ok:
            return await self.app(scope, receive, send)
        if path.startswith(("/api/", "/photos/", "/export")):
            return await JSONResponse({"error": "sign-in required"}, 401)(scope, receive, send)
        target = path + ("?" + scope["query_string"].decode() if scope.get("query_string") else "")
        return await RedirectResponse(f"/login?next={quote(target)}", 303)(scope, receive, send)


BASE_CSP = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")


class SecurityHeaders:
    """Security headers on every response. Pages may set their own form-action (the consent page allows the
    registered callback's site so the browser follows the redirect back to the app)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                if "content-security-policy" not in h:
                    h["Content-Security-Policy"] = BASE_CSP + "; form-action 'self'"
                h.setdefault("X-Content-Type-Options", "nosniff")
                h.setdefault("Referrer-Policy", "same-origin")
                h.setdefault("X-Frame-Options", "DENY")
                if config.PUBLIC_URL.startswith("https://"):
                    h.setdefault("Strict-Transport-Security", "max-age=31536000")
                if scope["path"].startswith(("/photos/", "/export")):
                    h["Cache-Control"] = "private, max-age=86400" if scope["path"].startswith("/photos/") else "no-store"
            await send(message)
        await self.app(scope, receive, send_with_headers)


# Order (outermost first): security headers, session cookie, sign-in gate, then the MCP auth middleware.
app.add_middleware(SignInGate)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY or secrets.token_hex(32),
                   session_cookie="workshop_session", max_age=auth.SESSION_DAYS * 86400, same_site="lax",
                   https_only=config.PUBLIC_URL.startswith("https://"))
app.add_middleware(SecurityHeaders)


@app.get("/health")
def health():
    db.one("SELECT 1 AS ok")
    return {"ok": True}


@app.get("/robots.txt")
def robots():
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


@app.api_route("/.well-known/oauth-protected-resource", methods=["GET", "OPTIONS"])
def prm_root():
    headers = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, OPTIONS",
               "Access-Control-Allow-Headers": "*"}
    return JSONResponse({
        "resource": config.MCP_URL,
        "authorization_servers": [config.PUBLIC_URL],
        "bearer_methods_supported": ["header"],
        "scopes_supported": [oauth.SCOPE],
    }, headers=headers)


from . import web, web_intake  # noqa: E402  (routes register themselves on `app`)

web.register(app)
web_intake.register(app)
