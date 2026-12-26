"""Voice notes for photo uploads: transcode any phone/browser audio with ffmpeg and transcribe via OpenRouter."""
import base64
import re
import secrets
import subprocess
import tempfile
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx

from . import config, costs, db, vision

MAX_VOICE_BYTES = 15 * 1024 * 1024
MAX_SECONDS = 120
API = "https://openrouter.ai/api/v1/chat/completions"

TRANSCRIBE_SYSTEM = (
    "Transcribe the workshop owner's voice note accurately. "
    "The speaker may use English, Latvian, or both, plus electronics/DIY part numbers, quantities, "
    "units (pcs, m, g, ml, V, A, Ω, mm), and shelf/box codes like W-S2-B05. "
    "Return ONLY the spoken text in the original language, formatting numbers and label codes cleanly "
    "(e.g. 'W dash S 2 dash B 05' -> 'W-S2-B05'). Do not add commentary or quotes. "
    "If there is only silence or background noise, return an empty string."
)


class VoiceError(ValueError):
    pass


def transcode_audio(data: bytes) -> tuple[bytes, bytes, float]:
    """Converts browser audio (iOS Safari MP4/AAC, Chrome WebM/Opus, WAV, etc.) to (mp3_bytes, wav_bytes, duration_s)."""
    if not data:
        raise VoiceError("Empty audio recording.")
    if len(data) > MAX_VOICE_BYTES:
        raise VoiceError("Voice note is larger than 15 MB.")
    with tempfile.TemporaryDirectory(prefix="ws_voice_") as td:
        tmp = Path(td)
        src = tmp / "in.bin"
        wav_path = tmp / "out.wav"
        mp3_path = tmp / "out.mp3"
        src.write_bytes(data)
        try:
            r1 = subprocess.run(
                ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                 "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-t", str(MAX_SECONDS), str(wav_path)],
                capture_output=True, timeout=30,
            )
            if r1.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size < 200:
                raise VoiceError("Could not read this audio recording.")
            r2 = subprocess.run(
                ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                 "-i", str(wav_path), "-ac", "1", "-ar", "16000", "-b:a", "32k", str(mp3_path)],
                capture_output=True, timeout=30,
            )
            if r2.returncode != 0 or not mp3_path.exists() or mp3_path.stat().st_size < 100:
                raise VoiceError("Could not compress this audio recording.")
            wav_bytes = wav_path.read_bytes()
            mp3_bytes = mp3_path.read_bytes()
        except subprocess.TimeoutExpired:
            raise VoiceError("Audio decoding took too long.")
        except FileNotFoundError:
            raise VoiceError("ffmpeg is not installed on the server.")
    duration_s = round(max(0.1, (len(wav_bytes) - 44) / 32000.0), 1)
    return mp3_bytes, wav_bytes, duration_s


def transcribe_wav(wav_bytes: bytes, model: str | None = None) -> tuple[str, Decimal]:
    """Sends 16 kHz mono WAV to OpenRouter `input_audio` and records the cost in ai_usage."""
    if not config.OPENROUTER_API_KEY:
        raise VoiceError("No OpenRouter key is set on the server.")
    if costs.budget_left_eur() <= 0:
        raise VoiceError("The monthly AI limit is reached. Raise it in Settings to continue.")
    model = model or db.get_setting("voice_model") or config.DEFAULT_SETTINGS["voice_model"]
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": TRANSCRIBE_SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": "Transcribe this workshop voice note."},
                {"type": "input_audio", "input_audio": {
                    "data": base64.b64encode(wav_bytes).decode(),
                    "format": "wav",
                }},
            ]},
        ],
        "temperature": 0.0,
        "max_tokens": 2048,
        "usage": {"include": True},
    }
    headers = {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}", "HTTP-Referer": config.PUBLIC_URL,
               "X-Title": "Workshop"}
    last_error = None
    for attempt in range(3):
        try:
            r = httpx.post(API, json=body, headers=headers, timeout=90)
            if r.status_code in (429, 500, 502, 503, 504):
                last_error = f"OpenRouter answered {r.status_code}"
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code != 200:
                raise VoiceError(f"Transcription failed ({r.status_code}): {r.text[:250]}")
            data = r.json()
            if "error" in data:
                raise VoiceError(f"OpenRouter error: {str(data['error'])[:250]}")
            usage = data.get("usage") or {}
            cost = usage.get("cost")
            if cost is None:
                p_in, p_out = vision._price(model)
                cost = usage.get("prompt_tokens", 0) * p_in + usage.get("completion_tokens", 0) * p_out
            eur = costs.record(None, "voice", model, usage.get("prompt_tokens"), usage.get("completion_tokens"), cost)
            content = data["choices"][0]["message"].get("content") or ""
            content = re.sub(r"<think>.*?</think>", "", content, flags=re.S | re.I).strip()
            content = content.strip('"\' \n\t')
            return content[:500], eur
        except httpx.HTTPError as e:
            last_error = str(e)
            time.sleep(3 * (attempt + 1))
    raise VoiceError(last_error or "OpenRouter did not answer.")


def save_voice_note(data: bytes) -> dict:
    """Transcodes, transcribes, saves the compact MP3 under DATA_DIR/photos/voice/, and inserts voice_notes."""
    mp3_bytes, wav_bytes, duration_s = transcode_audio(data)
    model = db.get_setting("voice_model") or config.DEFAULT_SETTINGS["voice_model"]
    transcript, eur = transcribe_wav(wav_bytes, model=model)
    uid = secrets.token_urlsafe(12).replace("-", "x").replace("_", "y")
    now = datetime.now(config.TZ)
    rel = f"voice/{now:%Y/%m}/{uid}.mp3"
    path = config.PHOTO_DIR / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mp3_bytes)
    with db.tx() as cur:
        cur.execute(
            "INSERT INTO voice_notes (uid, path, bytes, duration_s, transcript, model, cost_eur) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (uid, rel, len(mp3_bytes), duration_s, transcript, model, eur),
        )
        return cur.fetchone()


def get_voice_note(uid=None, voice_note_id=None):
    if uid:
        return db.one("SELECT * FROM voice_notes WHERE uid = %s", (uid,))
    if voice_note_id:
        return db.one("SELECT * FROM voice_notes WHERE id = %s", (voice_note_id,))
    return None


def voice_path(row):
    return config.PHOTO_DIR / row["path"]
