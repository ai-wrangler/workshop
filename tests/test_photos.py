"""Photos: HEIC/rotation/GPS, upload, analysis (model stubbed), review and accept, OpenCV count."""
import io

import numpy as np
from PIL import Image, ImageDraw

from app import costs, intake, photos, stock, vision, worker


def jpeg_with_gps_and_rotation(w=1200, h=800):
    img = Image.new("RGB", (w, h), "white")
    ImageDraw.Draw(img).rectangle([0, 0, 200, 100], fill="red")         # marks the original top-left
    exif = Image.Exif()
    exif[0x0112] = 6                                                      # orientation: rotate 90 cw
    exif[0x8825] = {1: "N", 2: (56.0, 57.0, 0.0), 3: "E", 4: (24.0, 6.0, 0.0)}   # GPS
    out = io.BytesIO()
    img.save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_upload_fixes_rotation_and_strips_gps(client):
    r = client.post("/api/intake", files={"file": ("IMG_0001.JPG", jpeg_with_gps_and_rotation(), "image/jpeg")})
    assert r.status_code == 200, r.text
    p = photos.get_photo(r.json()["thumb"].split("/")[2])
    assert (p["width"], p["height"]) == (800, 1200)                      # upright
    saved = Image.open(photos.original_path(p))
    assert not saved.getexif().get_ifd(0x8825) and 0x0112 not in saved.getexif()
    assert client.get(f"/photos/{p['uid']}/thumb.jpg").status_code == 200


def test_heic_upload(client):
    from pillow_heif import from_pillow
    img = Image.new("RGB", (640, 480), "blue")
    heif = from_pillow(img)
    out = io.BytesIO()
    heif.save(out, quality=80)
    r = client.post("/api/intake", files={"file": ("IMG_0002.HEIC", out.getvalue(), "image/heic")})
    assert r.status_code == 200, r.text


def test_not_a_photo(client):
    r = client.post("/api/intake", files={"file": ("x.jpg", b"not an image", "image/jpeg")})
    assert r.status_code == 422


def dots_image(n=23, seed=4):
    rng = np.random.default_rng(seed)
    img = Image.new("RGB", (1600, 1200), (245, 245, 240))
    d = ImageDraw.Draw(img)
    placed = []
    while len(placed) < n:
        x, y = rng.integers(80, 1520), rng.integers(80, 1120)
        if all((x - a) ** 2 + (y - b) ** 2 > 90 ** 2 for a, b in placed):
            placed.append((x, y))
            d.ellipse([x - 22, y - 14, x + 22, y + 14], fill=(40, 40, 45))
    return img


def test_opencv_count():
    from app import counting
    assert counting.count_blobs(dots_image(23))["count"] == 23
    assert counting.count_blobs(dots_image(57, seed=9))["count"] == 57


def fake_model(responses):
    calls = []

    def call(model, system, text, image, job_id=None, purpose="analyse", max_tokens=0):
        calls.append(purpose)
        costs.record(job_id, purpose, model, 1000, 200, 0.004)
        return responses[purpose], 0.0037
    return call, calls


def test_analysis_review_and_accept(client, monkeypatch):
    img = dots_image(23)
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    p = photos.save_upload(buf.getvalue(), "dots.jpg")
    job = intake.create_job(p["id"], "box W-S1-B01")
    first = {"items": [
        {"name": "Ceramic capacitor 100nF", "name_lv": "keramiskais kondensators", "category": "components", "kind": "part",
         "strategy": "estimate", "quantity": 20, "low": 15, "high": 30, "unit": "pcs", "reasoning": "Many small dark parts.",
         "identification": "likely", "box": {"x0": 0, "y0": 0, "x1": 1000, "y1": 1000}, "plain_background": True,
         "specs": [{"key": "capacitance", "value": "100 nF", "source": "general_knowledge"}], "suggest_spread_out": True},
        {"name": "Bag of 10k resistors", "category": "components", "strategy": "label", "quantity": 100, "unit": "pcs",
         "label_text": "10K 1/4W 100PCS", "ask_pack_opened": True, "reasoning": "Printed on the bag.",
         "identification": "sure", "box": {"x0": 0, "y0": 0, "x1": 300, "y1": 300}},
    ], "photo_quality": "good"}
    second = {"count": 22, "low": 21, "high": 24, "points": [], "identification": "likely", "reasoning": "Counted row by row."}
    call, calls = fake_model({"analyse": first, "second_look": second})
    monkeypatch.setattr(vision, "call_model", call)
    worker.process(worker._claim())
    job = intake.get_job(job["id"])
    assert job["status"] == "ready"
    cap, bag = job["candidates"]
    assert cap["data"]["counts"]["opencv"] == 23 and cap["data"]["counts"]["second_look"] == 22
    assert cap["data"]["quantity"] == 22
    assert bag["data"]["ask_pack_opened"]
    assert float(job["cost_eur"]) > 0
    page = client.get(f"/review/{job['id']}")
    assert "Was this pack opened?" in page.text and "Ceramic capacitor" in page.text
    # nothing is in stock before I accept
    assert stock.search_items("capacitor")[0] == []
    r = client.post(f"/review/candidates/{cap['id']}/accept",
                    data={"name": "Ceramic capacitor 100nF", "quantity": "23", "unit": "pcs", "method": "counted",
                          "choice": "new", "new_location": "W-S1-B01"})
    assert r.status_code == 303
    item = stock.search_items("kondensatori")[0][0]
    assert item["quantity"] == 23 and item["location"].startswith("W-S1-B01") and item["photo_uid"] == p["uid"]
    assert stock.item_history(item["id"])[0]["actor"] == "photo"
    # the same thing photographed again: offered as a duplicate, recount replaces
    job2 = intake.create_job(p["id"])
    monkeypatch.setattr(vision, "call_model", fake_model({"analyse": {"items": [first["items"][0]]}, "second_look": second})[0])
    worker.process(worker._claim())
    c = intake.get_job(job2["id"])["candidates"][0]
    assert c["matches"][0]["item_id"] == item["id"]
    r = client.post(f"/review/candidates/{c['id']}/accept", data={"quantity": "21", "method": "counted"})
    assert intake.get_candidate(c["id"])["decision"] == "pending"          # must choose first
    client.post(f"/review/candidates/{c['id']}/accept", data={"quantity": "21", "method": "counted",
                                                               "choice": f"recount:{item['id']}"})
    assert stock.get_item(item["id"])["quantity"] == 21


def test_budget_pauses_analysis(client, monkeypatch):
    from app import db
    db.set_setting("monthly_limit_eur", 0)
    buf = io.BytesIO()
    dots_image(3).save(buf, "JPEG")
    p = photos.save_upload(buf.getvalue())
    job = intake.create_job(p["id"])
    worker.process(worker._claim())
    assert intake.get_job(job["id"])["status"] == "paused_budget"


def test_box_clamping_and_dict_specs():
    from app import config
    assert config.DEFAULT_SETTINGS["vision_model"] == "qwen/qwen4-35b-a3b"
    assert vision._parse_json("<think>counting {1, 2}</think>\n```json\n{\"items\": []}\n```") == {"items": []}
    assert vision._box_list({"x0": 900, "y0": 1200, "x1": 100, "y1": -20}) == [100.0, 0.0, 900.0, 1000.0]
    cand = intake.candidate_from_ai({
        "name": "BME280 module",
        "quantity": 2,
        "specs": {"voltage": "3.3 V", "interface": {"value": "I2C", "source": "read"}},
    })
    assert cand["specs"]["voltage"] == {"value": "3.3 V", "source": "general_knowledge"}
    assert cand["specs"]["interface"] == {"value": "I2C", "source": "read"}


def sample_wav(seconds=1.0, sr=16000):
    import math
    import struct
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        frames = [struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / sr))) for i in range(int(sr * seconds))]
        w.writeframes(b"".join(frames))
    return buf.getvalue()


def test_voice_note_upload_and_photo_intake(client, anon, monkeypatch):
    from decimal import Decimal
    from app import voice
    wav_in = sample_wav(1.0)
    assert anon.post("/api/voice-note", files={"file": ("note.wav", wav_in, "audio/wav")}).status_code == 401

    seen_wav = []
    def fake_transcribe(wav_bytes, model=None):
        seen_wav.append(wav_bytes)
        assert wav_bytes[:4] == b"RIFF"
        return "box W-S2-B05, pack opened, 23 pcs", Decimal("0.0004")

    monkeypatch.setattr(voice, "transcribe_wav", fake_transcribe)
    r = client.post("/api/voice-note", files={"file": ("note.wav", wav_in, "audio/wav")})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["transcript"] == "box W-S2-B05, pack opened, 23 pcs"
    assert res["voice_note_id"] > 0 and res["audio_url"].startswith("/photos/voice/")
    assert seen_wav
    # Audio clip requires sign-in
    assert anon.get(res["audio_url"]).status_code == 401
    audio_resp = client.get(res["audio_url"])
    assert audio_resp.status_code == 200 and audio_resp.headers["content-type"] == "audio/mpeg" and len(audio_resp.content) > 200

    # Attach to a photo upload with empty text note -> auto-filled from voice transcript
    buf = io.BytesIO()
    dots_image(5).save(buf, "JPEG")
    r = client.post("/api/intake", files={"file": ("photo.jpg", buf.getvalue(), "image/jpeg")},
                    data={"note": "", "voice_note_id": str(res["voice_note_id"])})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]

    seen_prompt = []
    def fake_vision(model, system, text, image, job_id=None, purpose="analyse", max_tokens=0):
        seen_prompt.append(text)
        return {"items": [{"name": "10k resistors", "category": "components", "strategy": "label",
                           "quantity": 23, "unit": "pcs", "reasoning": "Owner said 23 pcs."}], "photo_quality": "good"}, Decimal("0.001")

    monkeypatch.setattr(vision, "call_model", fake_vision)
    worker.process(worker._claim())
    assert any("The owner says: box W-S2-B05, pack opened, 23 pcs" in t for t in seen_prompt)
    job = intake.get_job(job_id)
    assert job["voice_uid"] == res["uid"]
    assert job["candidates"][0]["data"].get("new_location") == "W-S2-B05"
    page = client.get(f"/review/{job_id}")
    assert page.status_code == 200 and res["audio_url"] in page.text and "<audio" in page.text


def test_multi_photo_same_item_intake(client, monkeypatch):
    from decimal import Decimal
    b1, b2 = io.BytesIO(), io.BytesIO()
    dots_image(2, seed=1).save(b1, "JPEG")
    dots_image(8, seed=2).save(b2, "JPEG")
    r = client.post(
        "/api/intake",
        files=[("files", ("front_label.jpg", b1.getvalue(), "image/jpeg")),
               ("files", ("back_compartments.jpg", b2.getvalue(), "image/jpeg"))],
        data={"note": "ferrule box W-S1-B04"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["photos"] == 2
    job_id = r.json()["job_id"]
    assert len(intake.job_photos(job_id)) == 2

    calls = []
    def fake_call(model, system, text, image_jpeg, job_id=None, purpose="analyse", max_tokens=0):
        calls.append((purpose, isinstance(image_jpeg, list), len(image_jpeg) if isinstance(image_jpeg, list) else 1, text))
        if purpose == "second_look":
            return {"count": 1070, "label_text": "1070PCS", "identification": "sure", "reasoning": "Confirmed label."}, Decimal("0.001")
        return {
            "items": [{
                "name": "Insulated wire ferrule assortment", "category": "cables", "kind": "lot",
                "strategy": "label", "quantity": 1070, "unit": "pcs", "label_text": "1070PCS",
                "contents": "White, grey, red, black, blue, green single and twin ferrules",
                "reasoning": "Front label states 1070PCS; second photo shows 11 filled compartments.",
                "identification": "sure", "photo_index": 2,
                "box": {"x0": 50, "y0": 50, "x1": 950, "y1": 950},
            }],
            "photo_quality": "good",
        }, Decimal("0.003")

    monkeypatch.setattr(vision, "call_model", fake_call)
    worker.process(worker._claim())
    assert calls[0][0] == "analyse" and calls[0][1] is True and calls[0][2] == 2 and "2 photos together" in calls[0][3]
    assert len(calls) == 2 and calls[1][0] == "second_look" and calls[1][1] is False

    page = client.get(f"/review/{job_id}")
    assert page.status_code == 200 and "Photo 1 of 2" in page.text and "Photo 2 of 2" in page.text
    cid = intake.get_job(job_id)["candidates"][0]["id"]
    r = client.post(f"/review/candidates/{cid}/accept", data={
        "name": "Insulated wire ferrule assortment", "quantity": "1070", "unit": "pcs",
        "method": "label", "choice": "new", "new_location": "W-S1-B04",
    })
    assert r.status_code == 303
    item_id = intake.get_candidate(cid)["result_item_id"]
    attached = stock.item_photos(item_id)
    assert len(attached) == 2 and attached[0]["is_primary"] is True
