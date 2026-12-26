"""Sign-in, items, free quantities, Latvian search, history and undo, export."""
from app import stock


def test_nothing_without_sign_in(anon):
    for path in ("/", "/items", "/items/1", "/review", "/settings", "/history", "/l/W-S1"):
        r = anon.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), path
    for path in ("/photos/abc/thumb.jpg", "/api/items/search?q=x", "/export.xlsx", "/api/intake/status"):
        r = anon.get(path)
        assert r.status_code == 401, path
        assert "item" not in r.text.lower()
    r = anon.post("/api/intake", files={"file": ("a.jpg", b"x")})
    assert r.status_code == 401


def test_mcp_needs_a_token(anon):
    r = anon.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                  headers={"Accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    assert 'resource_metadata="http://localhost/.well-known/oauth-protected-resource/mcp"' in r.headers["www-authenticate"]
    meta = anon.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == "http://localhost/mcp"
    meta_root = anon.get("/.well-known/oauth-protected-resource").json()
    assert meta_root["resource"] == "http://localhost/mcp"
    asm = anon.get("/.well-known/oauth-authorization-server").json()
    assert asm["registration_endpoint"] == "http://localhost/register"
    assert asm["code_challenge_methods_supported"] == ["S256"]
    assert set(asm["scopes_supported"]) == {"workshop", "offline_access"}


def test_wrong_password_and_rate_limit(anon):
    for _ in range(8):
        assert anon.post("/login", data={"password": "nope"}).status_code == 401
    assert anon.post("/login", data={"password": "nope"}).status_code == 429


def test_cross_site_post_refused(client):
    r = client.post("/projects", data={"name": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_security_headers(client):
    r = client.get("/items")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_free_quantity_and_allocations(client):
    item_id = stock.create_item({"name": "ESP32 DevKit", "quantity": 5, "qty_method": "counted", "category": "boards"}, "me")
    p = stock.create_project("Weather station", "me")
    stock.allocate(item_id, "reserved", 2, "me", project_id=p["id"])
    stock.allocate(item_id, "lent", 1, "me", note="to Janis")
    it = stock.get_item(item_id)
    assert (it["quantity"], it["free"]) == (5, 2)
    r = client.post(f"/items/{item_id}/allocate", data={"status": "built_in", "quantity": "3"})
    assert stock.get_item(item_id)["free"] == 2          # refused: only 2 free
    a = [a for a in stock.item_allocations(item_id) if a["status"] == "reserved"][0]
    stock.close_allocation(a["id"], "built_in", "me")
    assert stock.get_item(item_id)["free"] == 2
    stock.close_allocation(a["id"], "returned", "me")
    assert stock.get_item(item_id)["free"] == 4


def test_latvian_search(client):
    stock.create_item({"name": "Resistor 10k 1/4W", "quantity": 100, "category": "components"}, "me")
    stock.create_item({"name": "Socket head screw M3x8", "aliases": ["skrūves M3"], "quantity": 40,
                       "category": "fasteners"}, "me")
    stock.create_item({"name": "Lodalva 0.8 mm", "quantity": 250, "unit": "g", "category": "supplies"}, "me")
    names = lambda q: [r["name"] for r in stock.search_items(q)[0]]
    assert names("rezistori") == ["Resistor 10k 1/4W"]
    assert names("rezistors 10k") == ["Resistor 10k 1/4W"]
    assert names("skrūves") == ["Socket head screw M3x8"]
    assert names("skruves m3") == ["Socket head screw M3x8"]
    assert names("solder") == ["Lodalva 0.8 mm"]
    assert names("screws") == ["Socket head screw M3x8"]
    r = client.get("/items", params={"q": "rezistori"})
    assert "Resistor 10k" in r.text


def test_history_and_undo(client):
    item_id = stock.create_item({"name": "AA battery", "quantity": 8, "category": "power"}, "me")
    stock.change_quantity(item_id, "set", 6, "me", method="counted")
    stock.update_item(item_id, {"notes": "Eneloop"}, "ai:Claude")
    hist = stock.item_history(item_id)
    assert [h["actor"] for h in hist] == ["ai:Claude", "me", "me"]
    recount = [h for h in hist if h["action"] == "quantity_set"][0]
    r = client.post(f"/history/{recount['id']}/undo", data={"back_to": f"/items/{item_id}"})
    assert r.status_code == 303
    it = stock.get_item(item_id)
    assert it["quantity"] == 8 and it["notes"] == "Eneloop"          # later change to another field stays
    create = [h for h in stock.item_history(item_id) if h["action"] == "create"][0]
    stock.undo(create["id"], "me")
    assert stock.get_item(item_id)["archived"] is True                # undoing a creation archives, never deletes


def test_item_pages_render(client):
    item_id = stock.create_item({"name": "Prusa MK4", "category": "machines", "quantity": 1,
                                 "capabilities": {"build_volume": "250x210x220 mm", "nozzle": "0.4 mm"}}, "me")
    assert client.get(f"/items/{item_id}").status_code == 200
    assert client.get(f"/items/{item_id}/edit").status_code == 200
    for path in ("/items", "/items/new", "/add", "/review", "/projects", "/settings", "/history", "/locations",
                 "/connect", "/more"):
        assert client.get(path).status_code == 200, path


def test_create_item_from_form(client):
    r = client.post("/items/new", data={"name": "BME280 module", "aliases": "temperatūras sensors", "category": "sensors",
                                        "kind": "part", "quantity": "3", "unit": "pcs", "qty_method": "counted",
                                        "new_location": "W-S2-B05", "spec_key_0": "voltage", "spec_val_0": "3.3 V",
                                        "spec_src_0": "read"})
    assert r.status_code == 303
    it = stock.search_items("temperatūras sensors")[0][0]
    assert it["location"].startswith("W-S2-B05") and it["specs"]["voltage"]["source"] == "read"


def test_export(client):
    stock.create_item({"name": "PLA filament black", "quantity": 640, "unit": "g", "category": "supplies"}, "me")
    r = client.get("/export.xlsx")
    assert r.status_code == 200 and r.content[:2] == b"PK"
