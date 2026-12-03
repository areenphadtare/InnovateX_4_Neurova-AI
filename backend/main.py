import asyncio
import base64
import ipaddress
import json
import logging
import os
import math
import shutil
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from dotenv import load_dotenv
from pydantic import BaseModel, Field


load_dotenv(Path(__file__).parent / ".env")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("neurova.live")

LOCAL_MODEL_URL = os.getenv("NEUROVA_LOCAL_MODEL_URL", "http://127.0.0.1:11434/api/chat").strip()
LOCAL_MODEL = os.getenv("NEUROVA_LOCAL_MODEL", "").strip()
DATA_DIR = Path(os.getenv("NEUROVA_DATA_DIR", Path(__file__).parent / "data")).resolve()
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_VIDEO_ANALYSIS_BYTES = 512 * 1024 * 1024
MAX_VIDEO_DURATION_SECONDS = 3600
MIN_FRAME_INTERVAL_SECONDS = 4
MAX_HASH_DISTANCE = 5
VIDEO_ANALYSIS_DIR = DATA_DIR / "video-analyses"
VIDEO_SEGMENT_SECONDS = 30
VIDEO_SAMPLE_INTERVAL_SECONDS = 8

app = FastAPI(title="Neurova Live Capture API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["Content-Type"],
)


@dataclass
class LiveSession:
    id: str
    directory: Path
    started_at: str
    mime_type: str = "video/webm"
    filename: str = "live-capture.webm"
    chunks_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    frame_queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))
    events: list[dict] = field(default_factory=list)
    last_frame_hash: int | None = None
    last_frame_submitted_at: float = 0
    chunk_index: int = 0
    agent_error: str | None = None
    worker: asyncio.Task | None = None
    ended: bool = False


@dataclass
class VideoAnalysis:
    id: str
    directory: Path
    video_path: Path
    filename: str
    mime_type: str
    status: str = "queued"
    progress: int = 0
    duration_seconds: float = 0
    chunks: list[dict] = field(default_factory=list)
    overall_insight: str = ""
    error: str | None = None
    worker: asyncio.Task | None = None


sessions: dict[str, LiveSession] = {}
video_analyses: dict[str, VideoAnalysis] = {}


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    recent_observations: list[str] = Field(default_factory=list, max_length=10)


class StartSessionRequest(BaseModel):
    mime_type: str = Field(default="video/webm", max_length=80)
    filename: str = Field(default="live-capture.webm", min_length=1, max_length=120)


class ReviewRequest(BaseModel):
    status: Literal["verified", "rejected"]
    detail: str | None = Field(default=None, max_length=1000)


def _session_or_404(session_id: str) -> LiveSession:
    session = sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Live session not found.")
    return session


def _video_analysis_or_404(analysis_id: str) -> VideoAnalysis:
    analysis = video_analyses.get(analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Video analysis not found.")
    return analysis


async def _read_limited_body(request: Request, limit: int, label: str) -> bytes:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail=f"{label} exceeds the {limit // (1024 * 1024)} MB limit.")
        content.extend(chunk)
    return bytes(content)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_video_time(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, seconds_part = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds_part:02d}"


def _perceptual_hash(image_bytes: bytes) -> int:
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise ValueError("Frame is not a valid image.")
    resized = cv2.resize(image, (32, 32), interpolation=cv2.INTER_AREA)
    low_frequency = cv2.dct(np.float32(resized))[:8, :8]
    median = float(np.median(low_frequency[1:, :]))
    bits = low_frequency > median
    value = 0
    for bit in bits.flat:
        value = (value << 1) | int(bit)
    return value


def _hash_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def _validate_local_model_url() -> None:
    parsed = urlsplit(LOCAL_MODEL_URL)
    if parsed.scheme != "http" or not parsed.hostname:
        raise RuntimeError("Local model URL must be an HTTP endpoint on loopback.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError("Credentials and query parameters are not allowed in the local model URL.")
    try:
        host_is_loopback = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        host_is_loopback = parsed.hostname.lower() == "localhost"
    if not host_is_loopback:
        raise RuntimeError("This prototype only permits a loopback local model endpoint.")


def _local_model_request(
    prompt: str,
    image_bytes: bytes | list[bytes] | None = None,
    system_instruction: str | None = None,
    json_response: bool = False,
) -> str:
    if not LOCAL_MODEL:
        raise RuntimeError("No local model is configured. Set NEUROVA_LOCAL_MODEL in backend/.env.")
    _validate_local_model_url()
    user_message: dict = {"role": "user", "content": prompt}
    if image_bytes is not None:
        images = image_bytes if isinstance(image_bytes, list) else [image_bytes]
        user_message["images"] = [base64.b64encode(image).decode("ascii") for image in images]
    body = {
        "model": LOCAL_MODEL,
        "messages": [
            *([{"role": "system", "content": system_instruction}] if system_instruction else []),
            user_message,
        ],
        "stream": False,
        "options": {"temperature": 0.1},
    }
    if json_response:
        body["format"] = "json"
    request = urllib.request.Request(
        LOCAL_MODEL_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            message = f"Local model '{LOCAL_MODEL}' was not found by the inference server."
        elif error.code == 400:
            message = "The local inference server rejected the model request."
        else:
            message = f"Local inference server returned HTTP {error.code}."
        raise RuntimeError(message) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(
            "The local inference server could not be reached. Start it and verify NEUROVA_LOCAL_MODEL_URL."
        ) from error

    try:
        return result["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as error:
        raise RuntimeError("The local inference server returned an empty or unsupported response.") from error


async def _analyze_frame(session: LiveSession, item: dict) -> None:
    prompt = (
        "Review this single video frame. Return only JSON with keys needs_review "
        "(boolean) and observation (one short factual sentence). Set needs_review true "
        "only for a plainly visible, objective, documentation-relevant observation; "
        "otherwise return {\"needs_review\": false, \"observation\": \"\"}. Do not infer."
    )
    system_instruction = (
        "You are a visual documentation assistant observing a live operating-room video. "
        "Do not diagnose, assess anatomy, judge surgical correctness, recommend an action, "
        "or give procedural instructions. Describe only clearly visible facts. Uncertain "
        "observations must not be stated as facts."
    )
    raw = await asyncio.to_thread(
        _local_model_request,
        prompt,
        item["image"],
        system_instruction,
        True,
    )
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("The local model returned invalid observation JSON.") from error

    observation = result.get("observation")
    if result.get("needs_review") is not True or not isinstance(observation, str) or not observation.strip():
        return

    event_id = str(uuid.uuid4())
    evidence_path = session.directory / "evidence" / f"{event_id}.jpg"
    await asyncio.to_thread(evidence_path.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(evidence_path.write_bytes, item["image"])
    event = {
        "id": event_id,
        "sessionId": session.id,
        "index": len(session.events) + 1,
        "time": (
            _format_video_time(item["media_time_seconds"])
            if item.get("media_time_seconds") is not None
            else item["captured_at"]
        ),
        "mediaTimeSeconds": item.get("media_time_seconds"),
        "capturedAt": item["captured_at"],
        "title": "AI observation — clinician review",
        "detail": observation.strip()[:500],
        "type": "observation",
        "status": "pending",
        "source": f"{LOCAL_MODEL} · local video frame",
        "confidence": None,
        "needsReview": True,
        "evidenceUrl": f"/api/live-sessions/{session.id}/evidence/{event_id}",
    }
    session.events.append(event)
    await asyncio.to_thread(
        _append_json_line,
        session.directory / "events.jsonl",
        event,
    )


def _append_json_line(path: Path, value: dict) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(value, ensure_ascii=False) + "\n")


async def _analysis_worker(session: LiveSession) -> None:
    while True:
        item = await session.frame_queue.get()
        if item is None:
            return
        try:
            await _analyze_frame(session, item)
            session.agent_error = None
        except RuntimeError as error:
            session.agent_error = str(error)
            logger.warning("Frame analysis failed for session %s: %s", session.id, error)
        except Exception:
            session.agent_error = "Frame analysis failed unexpectedly. Check the backend logs."
            logger.exception("Unexpected frame analysis failure for session %s", session.id)


@app.get("/api/health")
async def health() -> dict:
    return {
        "status": "ok",
        "agent_configured": bool(LOCAL_MODEL),
        "processing_mode": "local-only",
        "model": LOCAL_MODEL or None,
        "storage": "local",
    }


@app.get("/api/health/agent")
async def check_agent() -> dict:
    if not LOCAL_MODEL:
        raise HTTPException(
            status_code=503,
            detail="No local model is configured. Set NEUROVA_LOCAL_MODEL and start a local Ollama server.",
        )
    try:
        response = await asyncio.to_thread(_local_model_request, "Reply with exactly: OK")
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    if not response:
        raise HTTPException(status_code=502, detail="The local model returned an empty readiness response.")
    return {"ready": True, "model": LOCAL_MODEL, "check": "passed", "processing_mode": "local-only"}


@app.on_event("startup")
async def restore_saved_sessions() -> None:
    await asyncio.to_thread(DATA_DIR.mkdir, parents=True, exist_ok=True)
    for directory in DATA_DIR.iterdir():
        if not directory.is_dir():
            continue
        try:
            session_id = str(uuid.UUID(directory.name))
            metadata = json.loads((directory / "session.json").read_text(encoding="utf-8"))
            events_path = directory / "events.jsonl"
            events = [
                json.loads(line)
                for line in events_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ] if events_path.exists() else []
            reviews_path = directory / "reviews.jsonl"
            if reviews_path.exists():
                for line in reviews_path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    review = json.loads(line)
                    event = next((item for item in events if item["id"] == review["event_id"]), None)
                    if event:
                        event["status"] = review["status"]
                        if review.get("detail") is not None:
                            event["detail"] = review["detail"]
            sessions[session_id] = LiveSession(
                id=session_id,
                directory=directory,
                started_at=metadata["started_at"],
                mime_type=metadata.get("mime_type", "video/webm"),
                filename=metadata.get("filename", "live-capture.webm"),
                events=events,
                ended=True,
            )
        except (ValueError, KeyError, json.JSONDecodeError, OSError) as error:
            logger.warning("Skipping unreadable saved session at %s: %s", directory, error)


@app.post("/api/live-sessions")
async def create_live_session(body: StartSessionRequest) -> dict:
    if not LOCAL_MODEL:
        raise HTTPException(
            status_code=503,
            detail="Live agent is not configured. Set NEUROVA_LOCAL_MODEL and start a local Ollama server.",
        )
    mime_type = body.mime_type.split(";", maxsplit=1)[0].strip().lower()
    if mime_type not in {"video/webm", "video/mp4"}:
        raise HTTPException(status_code=415, detail="Only WebM and MP4 recordings are supported.")
    extension = "mp4" if mime_type == "video/mp4" else "webm"
    filename = Path(body.filename).name[:120]
    if Path(filename).suffix.lower() not in {".mp4", ".webm"}:
        filename = f"{Path(filename).stem or 'video'}.{extension}"
    session_id = str(uuid.uuid4())
    directory = DATA_DIR / session_id
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    session = LiveSession(
        id=session_id,
        directory=directory,
        started_at=_now(),
        mime_type=mime_type,
        filename=filename,
    )
    await asyncio.to_thread(
        (directory / "session.json").write_text,
        json.dumps({
            "started_at": session.started_at,
            "ended_at": None,
            "mime_type": mime_type,
            "filename": filename,
        }),
        encoding="utf-8",
    )
    session.worker = asyncio.create_task(_analysis_worker(session))
    sessions[session_id] = session
    return {
        "session_id": session_id,
        "started_at": session.started_at,
        "model": LOCAL_MODEL,
        "filename": filename,
    }


@app.post("/api/live-sessions/{session_id}/chunks")
async def upload_recording_chunk(session_id: str, sequence: int, request: Request) -> dict:
    session = _session_or_404(session_id)
    if session.ended:
        raise HTTPException(status_code=409, detail="Recording session has ended.")
    if sequence < 0:
        raise HTTPException(status_code=400, detail="Chunk sequence must not be negative.")
    chunk = await _read_limited_body(request, MAX_CHUNK_BYTES, "Recording chunk")
    if not chunk:
        raise HTTPException(status_code=400, detail="Recording chunk is empty.")

    async with session.chunks_lock:
        if sequence != session.chunk_index:
            raise HTTPException(status_code=409, detail="Recording chunks arrived out of order.")
        await asyncio.to_thread(
            _append_bytes,
            session.directory / f"recording.{'mp4' if session.mime_type == 'video/mp4' else 'webm'}",
            chunk,
        )
        session.chunk_index += 1
    return {"saved": True, "sequence": sequence}


def _append_bytes(path: Path, content: bytes) -> None:
    with path.open("ab") as file:
        file.write(content)


@app.post("/api/live-sessions/{session_id}/frames")
async def submit_frame(
    session_id: str,
    captured_at: str,
    request: Request,
    media_time_seconds: float | None = None,
) -> dict:
    session = _session_or_404(session_id)
    if session.ended:
        raise HTTPException(status_code=409, detail="Analysis session has ended.")
    frame = await _read_limited_body(request, MAX_FRAME_BYTES, "Frame")
    if not frame:
        raise HTTPException(status_code=400, detail="Frame is empty.")
    if request.headers.get("content-type", "").split(";")[0].strip() != "image/jpeg":
        raise HTTPException(status_code=415, detail="Frames must be JPEG images.")
    try:
        datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Frame timestamp must be ISO 8601.") from error
    if media_time_seconds is not None and (
        not math.isfinite(media_time_seconds) or media_time_seconds < 0
    ):
        raise HTTPException(status_code=400, detail="Video timestamp must be a non-negative number.")
    try:
        frame_hash = await asyncio.to_thread(_perceptual_hash, frame)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    now = asyncio.get_running_loop().time()
    if session.last_frame_hash is not None:
        if _hash_distance(frame_hash, session.last_frame_hash) <= MAX_HASH_DISTANCE:
            return {"queued": False, "reason": "duplicate_frame"}
    if now - session.last_frame_submitted_at < MIN_FRAME_INTERVAL_SECONDS:
        return {"queued": False, "reason": "rate_limited"}
    if session.frame_queue.full():
        return {"queued": False, "reason": "analysis_busy"}

    session.last_frame_hash = frame_hash
    session.last_frame_submitted_at = now
    session.frame_queue.put_nowait({
        "image": frame,
        "captured_at": captured_at,
        "media_time_seconds": media_time_seconds,
    })
    return {"queued": True}


@app.get("/api/live-sessions/{session_id}/events")
async def get_live_events(session_id: str, after: int = 0) -> dict:
    session = _session_or_404(session_id)
    return {
        "events": [event for event in session.events if event["index"] > after],
        "agent_error": session.agent_error,
    }


@app.patch("/api/live-sessions/{session_id}/events/{event_id}")
async def review_live_event(session_id: str, event_id: str, body: ReviewRequest) -> dict:
    session = _session_or_404(session_id)
    event = next((item for item in session.events if item["id"] == event_id), None)
    if event is None:
        raise HTTPException(status_code=404, detail="Evidence item not found.")
    event["status"] = body.status
    if body.detail is not None:
        event["detail"] = body.detail
    review_record = {
        "event_id": event_id,
        "status": body.status,
        "detail": body.detail,
        "reviewed_at": _now(),
    }
    await asyncio.to_thread(_append_json_line, session.directory / "reviews.jsonl", review_record)
    return {"event": event}


@app.get("/api/live-sessions/{session_id}/evidence/{event_id}")
async def get_evidence(session_id: str, event_id: str) -> FileResponse:
    session = _session_or_404(session_id)
    event = next((item for item in session.events if item["id"] == event_id), None)
    if event is None:
        raise HTTPException(status_code=404, detail="Evidence item not found.")
    return FileResponse(session.directory / "evidence" / f"{event_id}.jpg", media_type="image/jpeg")


@app.get("/api/live-sessions/{session_id}/recording")
async def get_recording(session_id: str) -> FileResponse:
    session = _session_or_404(session_id)
    extension = "mp4" if session.mime_type == "video/mp4" else "webm"
    path = session.directory / f"recording.{extension}"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No recording chunks have been saved.")
    return FileResponse(path, media_type=session.mime_type, filename=session.filename or f"neurova-{session_id}.{extension}")


@app.post("/api/live-sessions/{session_id}/stop")
async def stop_live_session(session_id: str) -> dict:
    session = _session_or_404(session_id)
    if not session.ended:
        session.ended = True
        await asyncio.to_thread(
            (session.directory / "session.json").write_text,
            json.dumps({
                "started_at": session.started_at,
                "ended_at": _now(),
                "mime_type": session.mime_type,
                "filename": session.filename,
            }),
            encoding="utf-8",
        )
        await session.frame_queue.put(None)
        if session.worker:
            try:
                await asyncio.wait_for(session.worker, timeout=32)
            except asyncio.TimeoutError:
                logger.warning("Analysis worker did not stop in time for session %s", session.id)
    extension = "mp4" if session.mime_type == "video/mp4" else "webm"
    recording_path = session.directory / f"recording.{extension}"
    return {
        "stopped": True,
        "recording_saved": recording_path.exists(),
        "recording_url": f"/api/live-sessions/{session.id}/recording" if recording_path.exists() else None,
        "evidence_count": len(session.events),
    }


@app.post("/api/live-sessions/{session_id}/chat")
async def chat(session_id: str, body: ChatRequest) -> dict:
    session = _session_or_404(session_id)
    observations = "\n".join(f"- {item[:300]}" for item in body.recent_observations)
    prompt = (
        f"Unconfirmed video observations:\n{observations or '- None'}\n\n"
        f"Clinician question: {body.question.strip()}"
    )
    try:
        answer = await asyncio.to_thread(
            _local_model_request,
            prompt,
            None,
            (
                "You are a documentation assistant for a surgical team. Do not diagnose, "
                "prescribe, recommend treatment, provide surgical instructions, or infer "
                "facts not present in the supplied context. Answer briefly from the supplied "
                "observations. If information is unavailable, say so and ask the clinician "
                "to verify. AI observations are unconfirmed and must never be presented as facts."
            ),
        )
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    if not answer:
        raise HTTPException(status_code=502, detail="The local model returned an empty chat response.")
    return {"answer": answer, "model": LOCAL_MODEL}
