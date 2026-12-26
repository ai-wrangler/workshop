"""The connector: tools, annotations, build check, duplicates, keys, OAuth with consent."""
import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

from app import auth, stock

from .conftest import mcp_call, tool

READ_ONLY = {"workshop_overview", "search_items", "get_item", "check_build", "list_projects", "get_project"}


def test_tools_and_annotations(anon, key):
    tools = {t["name"]: t for t in mcp_call(anon, "tools/list", {}, key)["tools"]}
    assert READ_ONLY <= set(tools)
    for name, t in tools.items():
        assert t["annotations"]["readOnlyHint"] is (name in READ_ONLY), name
        assert "delete" not in name
    assert "ALWAYS call this before recommending" in tools["check_build"]["description"]


def test_instructions(anon, key):
    init = mcp_call(anon, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                         "clientInfo": {"name": "t", "version": "1"}}, key)
    text = init["instructions"]
    for phrase in ("call check_build", "NOT free", "uncertain", "say what differs", "only when the owner asks", "photo_missing"):
        assert phrase in text


def test_revoked_key_stops_working(anon):
    key_id, token = auth.create_key("temp")
    mcp_call(anon, "tools/list", {}, token)
    auth.revoke_key(key_id)
    mcp_call(anon, "tools/list", {}, token, expect=401)
    mcp_call(anon, "tools/list", {}, "wsk_made_up", expect=401)


def test_build_check_never_offers_built_in_parts(anon, key):
    display = stock.create_item({"name": "SSD1306 OLED display 0.96 inch I2C", "quantity": 1, "qty_method": "counted",
                                 "category": "displays", "specs": {"interface": "I2C", "voltage": "3.3-5 V"}}, "me")
    p = stock.create_project("Weather station", "me")
    stock.allocate(display, "built_in", 1, "me", project_id=p["id"])
    stock.create_item({"name": "DS18B20 temperature sensor", "quantity": 25, "qty_low": 18, "qty_high": 30,
                       "qty_method": "estimated", "category": "sensors", "specs": {"interface": "1-Wire"}}, "me")
    stock.create_item({"name": "BME280 temperature humidity pressure sensor", "quantity": 2, "qty_method": "counted",
                       "category": "sensors", "specs": {"interface": "I2C", "voltage": "3.3 V"}}, "me")
    stock.create_item({"name": "18650 Li-ion cell", "aliases": ["akumulators"], "quantity": 4, "qty_method": "counted",
                       "category": "power", "specs": {"capacity": "2600 mAh", "voltage": "3.7 V"}}, "me")
    res = tool(anon, key, "check_build", lines=[
        {"name": "temperature sensor", "quantity": 1, "must_have": {"interface": "I2C"}},
        {"name": "OLED display", "quantity": 1, "must_have": {"interface": "I2C"}},
        {"name": "18650 cell", "quantity": 2, "must_have": {"capacity": ">=2000mAh"}},
        {"name": "TP4056 charger module", "quantity": 1},
    ])
    sensor, disp, cell, charger = res["lines"]
    assert sensor["status"] == "have_enough" and sensor["matches"][0]["name"].startswith("BME280")
    assert any(s["name"].startswith("DS18B20") and "interface" in s["differing_specs"] for s in sensor["substitutes"])
    assert disp["status"] != "have_enough" and disp["missing_quantity"] == 1
    assert disp["held_elsewhere"][0]["not_free"][0]["project"] == "Weather station"
    assert cell["status"] == "have_enough" and cell["matches"][0]["location"]
    assert charger["status"] == "missing"
    assert {"name": "TP4056 charger module", "quantity": 1, "unit": "pcs", "status": "missing"} in res["summary"]["buy_candidates_before_substitutes"]


def test_uncertain_numbers_are_flagged(anon, key):
    stock.create_item({"name": "Jumper wire female-female", "quantity": 30, "qty_low": 20, "qty_high": 40,
                       "qty_method": "estimated", "category": "cables"}, "me")
    res = tool(anon, key, "check_build", lines=[{"name": "jumper wire", "quantity": 25}])
    line = res["lines"][0]
    assert line["matches"][0]["certainty"]["level"] == "low"
    assert line["ask_user_to_check"]


def test_add_items_duplicate_flow(anon, key):
    existing = stock.create_item({"name": "M3x8 socket head screw", "quantity": 40, "category": "fasteners"}, "me")
    res = tool(anon, key, "add_items", items=[
        {"name": "M3x8 socket head screws", "quantity": 20, "category": "fasteners"},
        {"name": "WS2812B LED strip", "quantity": 2, "unit": "m", "category": "components",
         "specs": {"voltage": "5 V"}},
    ])
    assert len(res["added"]) == 1 and res["added"][0]["item"]["photo_missing"] is True
    assert res["add_photo_links"][0].endswith("/photo")
    assert res["needs_decision"][0]["possible_duplicates"][0]["item_id"] == existing
    strip = stock.get_item(res["added"][0]["item"]["id"])
    assert strip["specs"]["voltage"]["source"] == "general_knowledge"
    assert stock.item_history(strip["id"])[0]["actor"] == "ai:key tests"
    res = tool(anon, key, "add_items", items=[{"name": "M3x8 socket head screws", "quantity": 20,
                                                "duplicate_decision": "add_stock", "duplicate_of": existing}])
    assert stock.get_item(existing)["quantity"] == 60
    tool(anon, key, "add_items", items=[{"name": "M3x8", "quantity": 55, "quantity_method": "counted",
                                          "duplicate_decision": "recount", "duplicate_of": existing}])
    assert stock.get_item(existing)["quantity"] == 55


def test_project_tools(anon, key):
    item = stock.create_item({"name": "TP4056 charger module", "quantity": 3, "category": "power"}, "me")
    p = tool(anon, key, "create_project", name="Logger", description="battery temperature logger")["project"]
    r = tool(anon, key, "reserve_parts", project_id=p["id"], parts=[{"item_id": item, "quantity": 2}])
    assert r["reserved"] and stock.get_item(item)["free"] == 1
    r = tool(anon, key, "reserve_parts", project_id=p["id"], parts=[{"item_id": item, "quantity": 5}])
    assert r["failed"]
    tool(anon, key, "use_parts", project_id=p["id"], parts=[{"item_id": item, "quantity": 1}])
    got = tool(anon, key, "get_item", item_id=item)
    assert {d["status"] for d in got["not_free_details"]} == {"reserved", "built in"}
    tool(anon, key, "return_parts", project_id=p["id"], parts=[{"item_id": item}])
    assert stock.get_item(item)["free"] == 3


def test_archive_is_not_delete(anon, key):
    item = stock.create_item({"name": "Broken multimeter", "quantity": 1, "category": "measuring"}, "me")
    tool(anon, key, "archive_item", item_id=item, reason="thrown away")
    assert stock.get_item(item)["archived"]
    assert tool(anon, key, "search_items", query="multimeter")["total"] == 0
    assert tool(anon, key, "search_items", query="multimeter", include_archived=True)["total"] == 1


# ---------- OAuth: registration, login, consent, PKCE, refresh ----------

def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _register(c, name="Claude", redirect="https://claude.ai/api/mcp/auth_callback"):
    r = c.post("/register", json={"client_name": name, "redirect_uris": [redirect], "token_endpoint_auth_method": "none",
                                  "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def _authorize(c, client_id, challenge, redirect="https://claude.ai/api/mcp/auth_callback"):
    return c.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                       "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
                                       "resource": "http://localhost/mcp", "scope": "workshop"})


def test_oauth_flow_with_consent(anon, client):
    client_id = _register(anon)
    verifier, challenge = _pkce()
    r = _authorize(anon, client_id, challenge)
    assert r.status_code == 302 and "/oauth/consent?req=" in r.headers["location"]
    consent_url = r.headers["location"].replace("http://localhost", "")
    # not signed in -> login first, nothing approved automatically
    r = anon.get(consent_url)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    page = client.get(consent_url)
    assert page.status_code == 200 and "Claude" in page.text and "claude.ai" in page.text
    assert "form-action 'self' https://claude.ai" in page.headers["content-security-policy"]
    req = parse_qs(urlparse(consent_url).query)["req"][0]
    r = client.post("/oauth/consent", data={"req": req, "decision": "allow"})
    assert r.status_code == 303
    back = urlparse(r.headers["location"])
    assert back.netloc == "claude.ai"
    q = parse_qs(back.query)
    assert q["state"] == ["xyz"]
    t = anon.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0], "client_id": client_id,
                                  "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "code_verifier": verifier})
    assert t.status_code == 200, t.text
    tok = t.json()
    assert tool(anon, tok["access_token"], "workshop_overview")["items"] == 0
    # refresh rotates
    r1 = anon.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert r1.status_code == 200, r1.text
    r2 = anon.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert r2.status_code == 400 and r2.json()["error"] == "invalid_grant"
    # history names the app
    tool(anon, r1.json()["access_token"], "add_items", items=[{"name": "Test thing", "quantity": 1}])
    from app import db
    assert db.one("SELECT actor FROM history ORDER BY id DESC LIMIT 1")["actor"] == "ai:Claude"
    # the code works once; replaying it ends everything issued from it
    again = anon.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0], "client_id": client_id,
                                      "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "code_verifier": verifier})
    assert again.status_code == 400
    mcp_call(anon, "tools/list", {}, r1.json()["access_token"], expect=401)


def test_oauth_deny_and_wrong_pkce(anon, client):
    client_id = _register(anon, "ChatGPT", "https://chatgpt.com/connector_platform_oauth_redirect")
    verifier, challenge = _pkce()
    r = _authorize(anon, client_id, challenge, "https://chatgpt.com/connector_platform_oauth_redirect")
    req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]
    r = client.post("/oauth/consent", data={"req": req, "decision": "deny"})
    assert "error=access_denied" in r.headers["location"]
    r = _authorize(anon, client_id, challenge, "https://chatgpt.com/connector_platform_oauth_redirect")
    req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]
    code = parse_qs(urlparse(client.post("/oauth/consent", data={"req": req, "decision": "allow"}).headers["location"]).query)["code"][0]
    t = anon.post("/token", data={"grant_type": "authorization_code", "code": code, "client_id": client_id,
                                  "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                                  "code_verifier": "wrong" * 10})
    assert t.status_code == 400


def test_loopback_redirect_any_port(anon, client):
    client_id = _register(anon, "Claude Code", "http://localhost:3118/callback")
    _, challenge = _pkce()
    r = _authorize(anon, client_id, challenge, "http://localhost:51234/callback")
    assert r.status_code == 302 and "/oauth/consent" in r.headers["location"]
    page = client.get(r.headers["location"].replace("http://localhost", ""))
    assert "localhost" in page.text and "Allow it only if you just started it yourself" in page.text


def test_oauth_offline_access_scope(anon, client):
    r = anon.post("/register", json={
        "client_name": "Claude",
        "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": "workshop offline_access",
    })
    assert r.status_code == 201, r.text
    client_id = r.json()["client_id"]
    verifier, challenge = _pkce()
    r = anon.get("/authorize", params={
        "response_type": "code", "client_id": client_id,
        "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "state": "oa1", "resource": "http://localhost/mcp", "scope": "workshop offline_access",
    })
    assert r.status_code == 302 and "/oauth/consent?req=" in r.headers["location"]
    req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]
    back = client.post("/oauth/consent", data={"req": req, "decision": "allow"}).headers["location"]
    code = parse_qs(urlparse(back).query)["code"][0]
    t = anon.post("/token", data={
        "grant_type": "authorization_code", "code": code, "client_id": client_id,
        "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "code_verifier": verifier,
    })
    assert t.status_code == 200, t.text
    tok = t.json()
    assert tool(anon, tok["access_token"], "workshop_overview")["items"] == 0
    refreshed = anon.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id,
    })
    assert refreshed.status_code == 200, refreshed.text
    assert tool(anon, refreshed.json()["access_token"], "workshop_overview")["items"] == 0


def test_revoked_app_loses_access(anon, client):
    from app import oauth
    client_id = _register(anon)
    verifier, challenge = _pkce()
    r = _authorize(anon, client_id, challenge)
    req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]
    code = parse_qs(urlparse(client.post("/oauth/consent", data={"req": req, "decision": "allow"}).headers["location"]).query)["code"][0]
    tok = anon.post("/token", data={"grant_type": "authorization_code", "code": code, "client_id": client_id,
                                    "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "code_verifier": verifier}).json()
    oauth.revoke_client(client_id)
    mcp_call(anon, "tools/list", {}, tok["access_token"], expect=401)
