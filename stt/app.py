"""Persian speech-to-text service for vumelk CRM.

One process holds the Nava model (Whisper large-v3-turbo fine-tuned on Persian,
CTranslate2 int8) in memory and serves it over HTTP. Django sends the recorded
voice here; the audio is processed in memory and never written to disk.

Endpoints
    GET  /health        model + queue status
    POST /transcribe    multipart field `file` (webm/ogg/m4a/mp3/wav)
                        header  Authorization: Bearer <STT_TOKEN>
                        -> {"text", "segments": [{start,end,text,conf}], "duration", "seconds"}

Settings (environment)
    STT_MODEL           default Nimruz/Nava-ct2 (HF repo or local folder)
    STT_DEVICE          auto | cpu | cuda             (default auto)
    STT_COMPUTE         int8 | int8_float16 | float16  (default: int8 on CPU, float16 on GPU)
    STT_THREADS         CPU threads for one transcription (default: all cores)
    STT_CONCURRENCY     transcriptions run at the same time (default 1)
    STT_QUEUE           extra requests allowed to wait before 503 (default 8)
    STT_MAX_SECONDS     longest accepted audio (default 180)
    STT_MAX_MB          largest accepted upload (default 15)
    STT_TOKEN           shared secret; empty = no auth (only behind localhost)
    STT_BEAM            beam size (default 1, measured best speed/accuracy)
"""
import asyncio
import contextlib
import io
import logging
import math
import os
import time

from fastapi import FastAPI, File, Header, HTTPException, UploadFile

log = logging.getLogger("stt")
logging.basicConfig(level=os.environ.get("STT_LOG", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")

MODEL = os.environ.get("STT_MODEL", "Nimruz/Nava-ct2")
DEVICE = os.environ.get("STT_DEVICE", "auto")
COMPUTE = os.environ.get("STT_COMPUTE", "")
THREADS = int(os.environ.get("STT_THREADS", "0") or 0)
CONCURRENCY = max(1, int(os.environ.get("STT_CONCURRENCY", "1")))
QUEUE = int(os.environ.get("STT_QUEUE", "8"))
MAX_SECONDS = float(os.environ.get("STT_MAX_SECONDS", "180"))
MAX_BYTES = int(float(os.environ.get("STT_MAX_MB", "15")) * 1024 * 1024)
TOKEN = os.environ.get("STT_TOKEN", "")
BEAM = int(os.environ.get("STT_BEAM", "1"))

_model = None
_sem = asyncio.Semaphore(CONCURRENCY)
_waiting = 0
_stats = {"served": 0, "failed": 0, "audio_sec": 0.0, "proc_sec": 0.0}


def _load():
    from faster_whisper import WhisperModel
    import ctranslate2

    dev = DEVICE
    if dev == "auto":
        dev = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    ct = COMPUTE or ("float16" if dev == "cuda" else "int8")
    t = time.time()
    m = WhisperModel(MODEL, device=dev, compute_type=ct, cpu_threads=THREADS,
                     num_workers=CONCURRENCY)
    log.info("loaded %s on %s/%s in %.1fs", MODEL, dev, ct, time.time() - t)
    return m, dev, ct


@contextlib.asynccontextmanager
async def lifespan(_app):
    global _model
    _model = _load()
    # warm-up so the first real request is not slow
    import numpy as np
    list(_model[0].transcribe(np.zeros(16000, dtype="float32"), language="fa")[0])
    yield


app = FastAPI(title="vumelk STT", version="1.0", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get("/health")
def health():
    return {"ok": _model is not None, "model": MODEL,
            "device": _model[1] if _model else None, "compute": _model[2] if _model else None,
            "busy": CONCURRENCY - _sem._value, "waiting": _waiting, **_stats}


def _decode(data):
    from faster_whisper.audio import decode_audio
    return decode_audio(io.BytesIO(data), sampling_rate=16000)


def _run(audio):
    segs, info = _model[0].transcribe(
        audio, language="fa", task="transcribe", beam_size=BEAM,
        without_timestamps=False, condition_on_previous_text=False,
        vad_filter=True, vad_parameters={"min_silence_duration_ms": 700, "speech_pad_ms": 300},
        temperature=[0.0, 0.2, 0.4],
        compression_ratio_threshold=2.4, no_speech_threshold=0.6,
    )
    out = []
    for s in segs:
        txt = s.text.strip()
        if not txt:
            continue
        out.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": txt,
                    # average token probability of the segment, 0..1
                    "conf": round(math.exp(s.avg_logprob), 3),
                    "no_speech": round(s.no_speech_prob, 3)})
    return out, info.duration


@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...), authorization: str = Header(default="")):
    global _waiting
    if TOKEN and authorization != f"Bearer {TOKEN}":
        raise HTTPException(401, "bad token")
    data = await file.read(MAX_BYTES + 1)
    if not data:
        raise HTTPException(400, "empty file")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "file too large")
    try:
        audio = await asyncio.to_thread(_decode, data)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(415, f"cannot decode audio: {type(e).__name__}")
    dur = len(audio) / 16000
    if dur < 0.3:
        raise HTTPException(422, "audio too short")
    if dur > MAX_SECONDS:
        raise HTTPException(413, f"audio longer than {int(MAX_SECONDS)} s")
    if _waiting >= QUEUE:
        raise HTTPException(503, "busy, try again")
    _waiting += 1
    queued = True
    try:
        async with _sem:
            _waiting -= 1
            queued = False
            t = time.time()
            try:
                segs, dur = await asyncio.to_thread(_run, audio)
            except Exception:
                _stats["failed"] += 1
                log.exception("transcription failed")
                raise HTTPException(500, "transcription failed")
            took = time.time() - t
    finally:
        if queued:  # cancelled while waiting
            _waiting -= 1
    _stats["served"] += 1
    _stats["audio_sec"] += dur
    _stats["proc_sec"] += took
    log.info("audio %.1fs processed in %.1fs", dur, took)
    return {"text": " ".join(s["text"] for s in segs), "segments": segs,
            "duration": round(dur, 2), "seconds": round(took, 2), "model": MODEL}
