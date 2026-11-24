"""Outbound-only device protocol. Device credentials never authorize browser APIs."""
from __future__ import annotations

import logging
import re
import secrets
from datetime import timedelta, timezone
from threading import BoundedSemaphore
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..database import get_db
from ..models import ESP32Command, ESP32Device, ESP32Media, User
from ..services import esp32_access as access, esp32_live as live, esp32_storage as storage
from .auth import is_preview_user

logger = logging.getLogger("concap.esp32")
router = APIRouter(prefix="/api/esp32-agent", tags=["esp32-device"])
_verification_slots = BoundedSemaphore(2)


def verify_limited(media):
    # Hold the slot inside the worker, even if its HTTP client disconnects.
    # Large recordings must not create an unbounded number of temporary files.
    if not _verification_slots.acquire(blocking=False):
        raise HTTPException(429, "Media verification is busy. Keep the SD copy and retry.",
                            headers={"Retry-After": "5"})
    try:
        return storage.verify_upload(media)
    finally:
        _verification_slots.release()


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Enroll(Body):
    pairing_code: SecretStr = Field(min_length=32, max_length=32)
    hardware_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    firmware: str = Field(min_length=1, max_length=60)


class FileInfo(Body):
    name: str = Field(min_length=1, max_length=96)
    size: int = Field(ge=0, le=2**32 - 1)

    @field_validator("name")
    @classmethod
    def safe_name(cls, value):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value) or ".." in value:
            raise ValueError("Invalid SD filename.")
        return value


class Status(Body):
    camera: bool
    microphone: bool
    sd: bool
    recording_audio: bool
    recording_video: bool
    audio_ms: int = Field(default=0, ge=0, le=2**32 - 1)
    video_ms: int = Field(default=0, ge=0, le=2**32 - 1)
    sd_total: int = Field(default=0, ge=0, le=2**63 - 1)
    sd_used: int = Field(default=0, ge=0, le=2**63 - 1)
    uploading: bool = False
    firmware: str = Field(default="", max_length=60)
    files: list[FileInfo] = Field(default_factory=list, max_length=100)
    files_truncated: bool = False


class Ack(Body):
    id: UUID
    ok: bool
    error_code: Literal["command_failed", "command_expired", "device_busy", "sd_unavailable",
                        "media_unavailable", "upload_failed", "execution_unknown"] | None = None


class Poll(Body):
    status: Status
    ack: Ack | None = None


class UploadInit(FileInfo):
    kind: Literal["audio", "video", "snapshot"]
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


async def read_limited(request, maximum):
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > maximum:
            raise HTTPException(413, "Device message exceeds the size limit.")
    return bytes(chunks)


async def parsed(request, cls):
    try:
        return cls.model_validate_json(await read_limited(request, 65536))
    except ValidationError:
        # No rejected inputs, device tokens, Wi-Fi data or tracebacks in errors.
        raise HTTPException(400, "Invalid device message.") from None


def current(db, device, **values):
    active_owner = select(User.id).where(
        User.id == device.user_id, User.org_id == device.org_id, User.is_active.is_(True),
    ).exists()
    result = db.execute(update(ESP32Device).where(
        ESP32Device.id == device.id, ESP32Device.token_hash == device.token_hash,
        ESP32Device.credential_version == device.credential_version,
        ESP32Device.revoked_at.is_(None), active_owner,
    ).values(**values))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(401, "The device was disconnected during this operation.")


@router.post("/enroll")
async def enroll(request: Request, response: Response, db: Session = Depends(get_db)):
    body = await parsed(request, Enroll)
    code = body.pairing_code.get_secret_value()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", code):
        raise HTTPException(400, "Invalid or expired pairing code.")
    code_hash = access.digest(code)
    row = db.query(ESP32Device).filter_by(pairing_hash=code_hash).first()
    user = db.get(User, row.user_id) if row else None
    if row is None or user is None or not user.is_active or user.org_id != row.org_id or is_preview_user(user):
        raise HTTPException(400, "Invalid or expired pairing code.")
    token = "ccesp_" + secrets.token_urlsafe(32)
    result = db.execute(update(ESP32Device).where(
        ESP32Device.id == row.id, ESP32Device.pairing_hash == code_hash,
        ESP32Device.pairing_expires_at > access.now(), ESP32Device.revoked_at.is_(None),
    ).values(token_hash=access.digest(token), pairing_hash=None, pairing_expires_at=None,
             hardware_id=body.hardware_id, status={"firmware": body.firmware}))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(400, "Invalid or expired pairing code.")
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"device_id": row.id, "token": token}


@router.post("/poll")
async def poll(request: Request, device: access.DeviceIdentity = Depends(access.device_auth), db: Session = Depends(get_db)):
    body = await parsed(request, Poll)
    current(db, device, status=body.status.model_dump(), last_seen_at=access.now())
    access.expire_commands(db, device.id)
    if body.ack:
        db.execute(update(ESP32Command).where(
            ESP32Command.id == str(body.ack.id), ESP32Command.device_id == device.id,
            ESP32Command.state.in_(("queued", "sent")),
        ).values(state="succeeded" if body.ack.ok else "failed",
                 error_code=None if body.ack.ok else (body.ack.error_code or "command_failed")))
    command = db.query(ESP32Command).filter(
        ESP32Command.device_id == device.id, ESP32Command.state.in_(("queued", "sent")),
        ESP32Command.expires_at > access.now(),
    ).order_by(ESP32Command.created_at).first()
    out = None
    if command:
        command.state = "sent"
        out = {"id": command.id, "action": command.action, "payload": command.payload,
               "expires_unix": int(command.expires_at.replace(tzinfo=timezone.utc).timestamp())}
    # Row lock above prevents an old poll overwriting a concurrent disconnect.
    saved = db.get(ESP32Device, device.id)
    db.refresh(saved)
    now = access.now()
    viewing = {"camera": bool(saved.preview_until and saved.preview_until > now),
               "audio": bool(saved.listen_until and saved.listen_until > now)}
    db.commit()
    return {"command": out, "view": viewing, "poll_after_ms": 1000}


@router.post("/frame")
async def frame(request: Request, device: access.DeviceIdentity = Depends(access.device_auth)):
    if not device.preview_until or device.preview_until <= access.now():
        raise HTTPException(409, "No camera viewer is active.")
    value = await read_limited(request, live.MAX_JPEG)
    if not value.startswith(b"\xff\xd8") or not value.endswith(b"\xff\xd9"):
        raise HTTPException(400, "Invalid camera frame.")
    live.put(access.live_key(device), "frame", value)
    return {"ok": True}


@router.post("/audio")
async def audio(request: Request, device: access.DeviceIdentity = Depends(access.device_auth)):
    if not device.listen_until or device.listen_until <= access.now():
        raise HTTPException(409, "No live listener is active.")
    value = await read_limited(request, live.MAX_PCM)
    if not value or len(value) % 2:
        raise HTTPException(400, "Invalid PCM16 audio packet.")
    live.put(access.live_key(device), "audio", value)
    return {"ok": True}


@router.post("/uploads/init")
async def upload_init(request: Request, device: access.DeviceIdentity = Depends(access.device_auth), db: Session = Depends(get_db)):
    body = await parsed(request, UploadInit)
    if not body.name.endswith(storage.EXTENSIONS[body.kind]) or not 0 < body.size <= storage.LIMITS[body.kind]:
        raise HTTPException(400, "Unsupported recording type or size. Keep the SD copy.")
    row = db.query(ESP32Media).filter_by(
        device_id=device.id, filename=body.name, sha256=body.sha256,
    ).first()
    if row and row.size != body.size:
        raise HTTPException(409, "Recording identity conflicts with an existing transfer.")
    if row and row.state == "complete":
        return {"media_id": row.id, "complete": True}
    if row is None:
        pending = db.query(ESP32Media).filter_by(device_id=device.id, state="pending").count()
        if pending >= 8:
            raise HTTPException(409, "Finish or retry the pending recordings before starting more transfers.")
        media_id = str(uuid4())
        row = ESP32Media(id=media_id, device_id=device.id, org_id=device.org_id, user_id=device.user_id,
                         filename=body.name, kind=body.kind, size=body.size, sha256=body.sha256,
                         object_key=storage.object_key(device.org_id, device.user_id, media_id, body.kind),
                         credential_version=device.credential_version)
        db.add(row)
    else:
        if row.credential_version != device.credential_version:
            row.verification_started_at = None
        row.credential_version = device.credential_version
    try:
        current(db, device, last_seen_at=access.now())
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This transfer was initialized concurrently. Retry.") from None
    try:
        # A lost completion response must not force an immutable object overwrite.
        try:
            await run_in_threadpool(storage.metadata, row)
            return {"media_id": row.id, "already_uploaded": True, "complete": False}
        except storage.DeviceStorageError:
            pass
        upload_url = await run_in_threadpool(storage.begin_upload, row)
    except storage.DeviceStorageError:
        raise HTTPException(503, "Could not prepare private storage. Keep the SD copy and retry.") from None
    return {"media_id": row.id, "upload_url": upload_url, "complete": False}


@router.post("/uploads/{media_id}/complete")
async def complete(media_id: str, device: access.DeviceIdentity = Depends(access.device_auth), db: Session = Depends(get_db)):
    row = db.query(ESP32Media).filter_by(
        id=access.identifier(media_id), device_id=device.id, org_id=device.org_id, user_id=device.user_id,
    ).first()
    if row is None:
        raise HTTPException(404, "Transfer not found.")
    if row.state == "complete":
        return {"media_id": row.id, "complete": True}
    claim_time = access.now()
    claim = db.execute(update(ESP32Media).where(
        ESP32Media.id == row.id, ESP32Media.state == "pending",
        ESP32Media.credential_version == device.credential_version,
        or_(ESP32Media.verification_started_at.is_(None),
            ESP32Media.verification_started_at < claim_time - timedelta(minutes=15)),
    ).values(verification_started_at=claim_time))
    if claim.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Another completion is checking this transfer. Retry later.")
    db.commit()
    try:
        generation = await run_in_threadpool(verify_limited, row)
        current(db, device, last_seen_at=access.now(), last_synced_at=access.now())
        finished = db.execute(update(ESP32Media).where(
            ESP32Media.id == row.id, ESP32Media.state == "pending",
            ESP32Media.verification_started_at == claim_time,
            ESP32Media.credential_version == device.credential_version,
        ).values(state="complete", generation=generation, verification_started_at=None))
        if finished.rowcount != 1:
            raise HTTPException(409, "Transfer changed while it was being checked. Retry.")
        db.commit()
    except Exception as exc:
        db.rollback()
        db.execute(update(ESP32Media).where(
            ESP32Media.id == row.id, ESP32Media.state == "pending",
            ESP32Media.verification_started_at == claim_time,
        ).values(verification_started_at=None))
        db.commit()
        if isinstance(exc, HTTPException):
            raise
        logger.warning("esp32_completion_failed device_id=%s error_type=%s", device.id, type(exc).__name__)
        raise HTTPException(503, "The recording could not be verified. Keep the SD copy and retry.") from None
    logger.info("esp32_media_saved device_id=%s media_id=%s", device.id, row.id)
    return {"media_id": row.id, "complete": True}
