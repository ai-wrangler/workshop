"""OAuth 2.1 authorization server for the connector (dynamic client registration + PKCE), stored in PostgreSQL.

The SDK serves /authorize, /token, /register, /revoke and the metadata. `authorize` sends the browser to
our own consent page; nothing is approved automatically. Personal access keys (wsk_...) are accepted
in `load_access_token` too, bound to the full /mcp address so the SDK's resource check accepts them.
"""
import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import anyio
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RefreshToken, RegistrationError, TokenError)
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull, OAuthToken

from . import auth, config, db
from .db import J

SCOPE = "workshop"
ACCESS_SECONDS = 3600
REFRESH_DAYS = 90
CODE_SECONDS = 300
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]", "::1")


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _same_resource(resource):
    return (resource or "").rstrip("/") == config.MCP_URL.rstrip("/")


def is_loopback(uri):
    p = urlparse(str(uri))
    return p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1", "::1")


class WorkshopClient(OAuthClientInformationFull):
    """Registered client. Loopback redirects (Claude Code) match with any port, as RFC 8252 asks."""

    def validate_redirect_uri(self, redirect_uri):
        if redirect_uri is not None and is_loopback(redirect_uri):
            want = urlparse(str(redirect_uri))
            for registered in self.redirect_uris or []:
                have = urlparse(str(registered))
                if is_loopback(registered) and have.hostname == want.hostname and have.path == want.path:
                    return redirect_uri
            raise InvalidRedirectUriError(f"Redirect URI '{redirect_uri}' not registered for client")
        return super().validate_redirect_uri(redirect_uri)


def client_name(client_id):
    row = db.one("SELECT info FROM oauth_clients WHERE client_id = %s", (client_id,))
    if not row:
        return "unknown app"
    return (row["info"].get("client_name") or "unnamed app").strip()[:60]


def actor_for(access_token):
    """History actor for a connector call: ai:<app name> or ai:key <key name>."""
    if access_token is None:
        return "ai:unknown"
    cid = access_token.client_id
    if cid.startswith("key:"):
        row = db.one("SELECT name FROM api_keys WHERE id = %s", (int(cid[4:]),))
        return f"ai:key {row['name'] if row else cid}"
    return f"ai:{client_name(cid)}"


# ---------- sync database work (run in a thread from the async provider) ----------

def _get_client(client_id):
    row = db.one("SELECT info FROM oauth_clients WHERE client_id = %s AND revoked_at IS NULL", (client_id,))
    return WorkshopClient.model_validate(row["info"]) if row else None


def _register(info):
    for uri in info.redirect_uris or []:
        p = urlparse(str(uri))
        if not (p.scheme == "https" or is_loopback(uri)):
            raise RegistrationError("invalid_redirect_uri", "Redirect URIs must use https, or http on localhost.")
    info.scope = f"{SCOPE} offline_access"
    with db.tx() as cur:
        cur.execute("INSERT INTO oauth_clients (client_id, info) VALUES (%s, %s)",
                    (info.client_id, J(info.model_dump(mode="json", exclude_none=True))))
        cur.execute("DELETE FROM oauth_requests WHERE created_at < now() - interval '1 day'")


def _save_request(client_id, params):
    rid = secrets.token_urlsafe(24)
    with db.tx() as cur:
        cur.execute("INSERT INTO oauth_requests (id, client_id, params) VALUES (%s, %s, %s)",
                    (rid, client_id, J(params.model_dump(mode="json"))))
    return rid


def pending_request(rid):
    """An authorize request waiting for consent (10 minutes), with its client, or None."""
    row = db.one("SELECT r.*, c.info, c.revoked_at FROM oauth_requests r JOIN oauth_clients c USING (client_id) "
                 "WHERE r.id = %s AND r.used_at IS NULL AND r.created_at > now() - interval '10 minutes'", (rid,))
    if not row or row["revoked_at"]:
        return None
    return row


def approve(rid):
    """Called when I press Allow: makes a one-time code and returns the redirect back to the app."""
    from mcp.server.auth.provider import construct_redirect_uri
    with db.tx() as cur:
        row = cur.execute("SELECT * FROM oauth_requests WHERE id = %s AND used_at IS NULL "
                          "AND created_at > now() - interval '10 minutes' FOR UPDATE", (rid,)).fetchone()
        if not row:
            return None
        params = row["params"]
        code = secrets.token_urlsafe(32)
        data = {
            "code": "", "scopes": sorted(set((params.get("scopes") or []) + [SCOPE])),
            "expires_at": time.time() + CODE_SECONDS,
            "client_id": row["client_id"], "code_challenge": params["code_challenge"],
            "redirect_uri": params["redirect_uri"],
            "redirect_uri_provided_explicitly": params["redirect_uri_provided_explicitly"],
            "resource": config.MCP_URL, "subject": "owner",
        }
        cur.execute("INSERT INTO oauth_codes (code_hash, client_id, data, expires_at) VALUES (%s,%s,%s,%s)",
                    (_hash(code), row["client_id"], J(data), datetime.now(timezone.utc) + timedelta(seconds=CODE_SECONDS)))
        cur.execute("UPDATE oauth_requests SET used_at = now() WHERE id = %s", (rid,))
    return construct_redirect_uri(params["redirect_uri"], code=code, state=params.get("state"))


def deny(rid):
    from mcp.server.auth.provider import construct_redirect_uri
    with db.tx() as cur:
        row = cur.execute("UPDATE oauth_requests SET used_at = now() WHERE id = %s AND used_at IS NULL RETURNING params",
                          (rid,)).fetchone()
    if not row:
        return None
    return construct_redirect_uri(row["params"]["redirect_uri"], error="access_denied",
                                  error_description="The owner did not allow access.", state=row["params"].get("state"))


def _load_code(client_id, code):
    row = db.one("SELECT data, used_at FROM oauth_codes WHERE code_hash = %s AND client_id = %s", (_hash(code), client_id))
    if not row:
        return None
    if row["used_at"]:                     # a reused code: revoke whatever it produced
        with db.tx() as cur:
            cur.execute("UPDATE oauth_tokens SET revoked_at = now() WHERE grant_id = %s AND revoked_at IS NULL", (_hash(code),))
        return None
    return AuthorizationCode(**{**row["data"], "code": code})


def _issue(cur, client_id, scopes, grant_id):
    scopes = sorted(set((scopes or []) + [SCOPE]))
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
    now = datetime.now(timezone.utc)
    cur.execute("INSERT INTO oauth_tokens (token_hash, kind, client_id, scopes, resource, grant_id, expires_at) "
                "VALUES (%s,'access',%s,%s,%s,%s,%s)",
                (_hash(access), client_id, scopes, config.MCP_URL, grant_id, now + timedelta(seconds=ACCESS_SECONDS)))
    cur.execute("INSERT INTO oauth_tokens (token_hash, kind, client_id, scopes, resource, grant_id, expires_at) "
                "VALUES (%s,'refresh',%s,%s,%s,%s,%s)",
                (_hash(refresh), client_id, scopes, config.MCP_URL, grant_id, now + timedelta(days=REFRESH_DAYS)))
    return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_SECONDS,
                      refresh_token=refresh, scope=" ".join(scopes))


def _exchange_code(client_id, code):
    with db.tx() as cur:
        row = cur.execute("UPDATE oauth_codes SET used_at = now() WHERE code_hash = %s AND used_at IS NULL "
                          "AND expires_at > now() RETURNING data", (_hash(code),)).fetchone()
        if not row:
            raise TokenError("invalid_grant", "authorization code is invalid or already used")
        return _issue(cur, client_id, row["data"]["scopes"], _hash(code))


def _load_refresh(client_id, token):
    row = db.one("SELECT * FROM oauth_tokens WHERE token_hash = %s AND kind = 'refresh'", (_hash(token),))
    if not row or row["client_id"] != client_id:
        return None
    if row["revoked_at"]:
        # a rotated refresh token used again: someone may have copied it, end the whole grant.
        # Within 60 s it is more likely a client retrying a refresh, so it is only refused.
        if row["last_used_at"] is not None and row["last_used_at"] < datetime.now(timezone.utc) - timedelta(seconds=60):
            with db.tx() as cur:
                cur.execute("UPDATE oauth_tokens SET revoked_at = now() WHERE grant_id = %s AND revoked_at IS NULL", (row["grant_id"],))
        return None
    if _client_revoked(client_id):
        return None
    return RefreshToken(token=token, client_id=client_id, scopes=row["scopes"],
                        expires_at=int(row["expires_at"].timestamp()) if row["expires_at"] else None,
                        resource=row["resource"], subject="owner")


def _client_revoked(client_id):
    row = db.one("SELECT revoked_at FROM oauth_clients WHERE client_id = %s", (client_id,))
    return not row or row["revoked_at"] is not None


def _exchange_refresh(client_id, token, scopes):
    with db.tx() as cur:
        row = cur.execute("UPDATE oauth_tokens SET revoked_at = now(), last_used_at = now() WHERE token_hash = %s "
                          "AND kind = 'refresh' AND revoked_at IS NULL RETURNING grant_id", (_hash(token),)).fetchone()
        if not row:
            raise TokenError("invalid_grant", "refresh token is invalid")
        cur.execute("UPDATE oauth_tokens SET revoked_at = now() WHERE grant_id = %s AND kind = 'access' AND revoked_at IS NULL",
                    (row["grant_id"],))
        return _issue(cur, client_id, scopes or [SCOPE], row["grant_id"])


def _load_access(token):
    key = auth.check_key(token)
    if key:
        return AccessToken(token=token, client_id=f"key:{key['id']}", scopes=[SCOPE], resource=config.MCP_URL,
                           subject="owner")
    if token.startswith(auth.KEY_PREFIX):
        return None
    row = db.one("SELECT t.*, c.revoked_at AS client_revoked FROM oauth_tokens t JOIN oauth_clients c USING (client_id) "
                 "WHERE t.token_hash = %s AND t.kind = 'access'", (_hash(token),))
    if not row or row["revoked_at"] or row["client_revoked"] or (row["expires_at"] and row["expires_at"] < datetime.now(timezone.utc)):
        return None
    if row["last_used_at"] is None or row["last_used_at"] < datetime.now(timezone.utc) - timedelta(minutes=1):
        with db.tx() as cur:
            cur.execute("UPDATE oauth_tokens SET last_used_at = now() WHERE token_hash = %s", (row["token_hash"],))
    return AccessToken(token=token, client_id=row["client_id"], scopes=row["scopes"], resource=row["resource"],
                       expires_at=int(row["expires_at"].timestamp()) if row["expires_at"] else None, subject="owner")


def _revoke(token):
    with db.tx() as cur:
        row = cur.execute("SELECT grant_id FROM oauth_tokens WHERE token_hash = %s", (_hash(token),)).fetchone()
        if row:
            cur.execute("UPDATE oauth_tokens SET revoked_at = now() WHERE grant_id = %s AND revoked_at IS NULL", (row["grant_id"],))


# ---------- connected apps (Settings page) ----------

def connected_apps():
    return db.all_(
        "SELECT c.client_id, c.info, c.created_at, c.revoked_at, "
        "max(t.last_used_at) AS last_used, count(t.*) FILTER (WHERE t.revoked_at IS NULL AND t.kind='refresh' AND t.expires_at > now()) AS active "
        "FROM oauth_clients c LEFT JOIN oauth_tokens t USING (client_id) GROUP BY c.client_id "
        "HAVING count(t.*) > 0 OR c.created_at > now() - interval '1 day' ORDER BY c.revoked_at NULLS FIRST, max(t.last_used_at) DESC NULLS LAST")


def revoke_client(client_id):
    with db.tx() as cur:
        cur.execute("UPDATE oauth_clients SET revoked_at = now() WHERE client_id = %s", (client_id,))
        cur.execute("UPDATE oauth_tokens SET revoked_at = now() WHERE client_id = %s AND revoked_at IS NULL", (client_id,))


# ---------- the provider the SDK calls ----------

class WorkshopOAuthProvider:
    async def get_client(self, client_id):
        return await anyio.to_thread.run_sync(_get_client, client_id)

    async def register_client(self, client_info):
        await anyio.to_thread.run_sync(_register, client_info)

    async def authorize(self, client, params: AuthorizationParams):
        if params.resource and not _same_resource(params.resource):
            raise AuthorizeError("invalid_target", f"This server only issues tokens for {config.MCP_URL}")
        for s in params.scopes or []:
            if s not in (SCOPE, "offline_access"):
                raise AuthorizeError("invalid_scope", f"Unknown scope {s}")
        rid = await anyio.to_thread.run_sync(_save_request, client.client_id, params)
        return f"{config.PUBLIC_URL}/oauth/consent?req={rid}"

    async def load_authorization_code(self, client, authorization_code):
        return await anyio.to_thread.run_sync(_load_code, client.client_id, authorization_code)

    async def exchange_authorization_code(self, client, authorization_code):
        return await anyio.to_thread.run_sync(_exchange_code, client.client_id, authorization_code.code)

    async def load_refresh_token(self, client, refresh_token):
        return await anyio.to_thread.run_sync(_load_refresh, client.client_id, refresh_token)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        return await anyio.to_thread.run_sync(_exchange_refresh, client.client_id, refresh_token.token, scopes)

    async def load_access_token(self, token):
        return await anyio.to_thread.run_sync(_load_access, token)

    async def revoke_token(self, token):
        await anyio.to_thread.run_sync(_revoke, token.token)
