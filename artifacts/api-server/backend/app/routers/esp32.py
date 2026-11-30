"""Signed-in user's device UI. A device token can never call these routes."""
from __future__ import annotations

import io
import logging
import re
import secrets
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import ESP32Command, ESP32Device, ESP32Media, MeetingDocument, User
from ..services import esp32_access as access, esp32_live as live, esp32_storage as storage
from ..services.meeting_intelligence import generate_transcript_id
from .auth import is_preview_user, require_user

logger = logging.getLogger("concap.esp32")
router = APIRouter(prefix="/api/esp32", tags=["esp32"])


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PairBody(StrictBody):
    permission: Literal[True]


class CreateBody(PairBody):
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def name_valid(cls, value):
        value = value.strip()
        if not value or any(ord(c) < 32 for c in value):
            raise ValueError("Enter a device name.")
        return value


class CameraSettings(StrictBody):
    frame: Literal["QVGA", "VGA", "SVGA"] | None = None
    quality: int | None = Field(default=None, ge=4, le=63)
    mirror: bool | None = None
    vflip: bool | None = None


class CommandBody(StrictBody):
    request_id: UUID
    action: Literal["start_audio", "stop_audio", "start_video", "stop_video", "start_both",
                    "stop_both", "snapshot", "refresh_files", "upload_file", "camera_settings"]
    filename: str | None = Field(default=None, max_length=96)
    settings: CameraSettings | None = None


class ViewBody(StrictBody):
    camera: bool
    audio: bool


def _pair(db, device):
    code = secrets.token_urlsafe(24)
    device.pairing_hash = access.digest(code)
    device.pairing_expires_at = access.now() + timedelta(minutes=10)
    device.token_hash = None
    device.revoked_at = None
    device.last_seen_at = None
    device.preview_until = device.listen_until = None
    device.credential_version = (device.credential_version or 0) + 1
    device.status = {}
    live.clear(device.id)
    db.query(ESP32Command).filter(
        ESP32Command.device_id == device.id, ESP32Command.state.in_(("queued", "sent")),
    ).update({"state": "expired", "error_code": "device_repaired"}, synchronize_session=False)
    db.commit()
    return {"device": access.device_out(device), "pairing_code": code,
            "expires_at": access.iso(device.pairing_expires_at)}


@router.get("/devices")
def devices(db: Session = Depends(get_db), user: User = Depends(require_user)):
    allowed = bool(user.org_id and not is_preview_user(user))
    rows = db.query(ESP32Device).filter_by(user_id=user.id, org_id=user.org_id).order_by(ESP32Device.created_at.desc()).all() if allowed else []
    return {"items": [access.device_out(row) for row in rows], "can_pair": allowed}


@router.post("/devices", status_code=201)
def create(body: CreateBody, response: Response, db: Session = Depends(get_db), user: User = Depends(require_user)):
    access.personal(user)
    if db.query(ESP32Device).filter_by(user_id=user.id, org_id=user.org_id).count() >= 10:
        raise HTTPException(409, "This workspace account already has ten devices. Re-pair an existing device.")
    row = ESP32Device(id=str(uuid4()), org_id=user.org_id, user_id=user.id, name=body.name, credential_version=0)
    db.add(row)
    db.flush()
    response.headers["Cache-Control"] = "no-store"
    return _pair(db, row)


@router.post("/devices/{device_id}/pair")
def pair(device_id: str, body: PairBody, response: Response, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.owned(db, user, device_id)
    response.headers["Cache-Control"] = "no-store"
    return _pair(db, row)


@router.delete("/devices/{device_id}")
def disconnect(device_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.owned(db, user, device_id)
    row.token_hash = row.pairing_hash = None
    row.pairing_expires_at = row.preview_until = row.listen_until = None
    row.revoked_at = access.now()
    row.credential_version += 1
    db.query(ESP32Command).filter(
        ESP32Command.device_id == row.id, ESP32Command.state.in_(("queued", "sent")),
    ).update({"state": "expired", "error_code": "device_disconnected"}, synchronize_session=False)
    db.commit()
    live.clear(row.id)
    return {"ok": True}


@router.get("/devices/{device_id}")
def device_status(device_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.owned(db, user, device_id)
    access.expire_commands(db, row.id)
    db.commit()
    commands = db.query(ESP32Command).filter_by(device_id=row.id).order_by(ESP32Command.created_at.desc()).limit(10).all()
    return {"device": access.device_out(row), "commands": [access.command_out(c) for c in commands]}


@router.post("/devices/{device_id}/commands", status_code=202)
def command(device_id: str, body: CommandBody, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.owned(db, user, device_id)
    if not access.connected(row):
        raise HTTPException(409, "Device offline. Commands are not saved for later execution.")
    # Serialize producers and revocation before checking the one-command queue.
    locked = db.execute(update(ESP32Device).where(
        ESP32Device.id == row.id, ESP32Device.token_hash == row.token_hash,
        ESP32Device.revoked_at.is_(None),
    ).values(last_seen_at=ESP32Device.last_seen_at))
    if locked.rowcount != 1:
        raise HTTPException(409, "Device disconnected.")
    previous = db.query(ESP32Command).filter_by(device_id=row.id, request_id=str(body.request_id)).first()
    if previous:
        return {"command": access.command_out(previous)}
    access.expire_commands(db, row.id)
    if db.query(ESP32Command).filter(ESP32Command.device_id == row.id, ESP32Command.state.in_(("queued", "sent"))).first():
        raise HTTPException(409, "Wait for the previous command to finish or expire.")
    payload = {}
    if body.action == "upload_file":
        names = {item["name"] for item in (row.status or {}).get("files", [])}
        if not body.filename or body.filename not in names:
            raise HTTPException(400, "Refresh the SD file list, then choose a file shown there.")
        if (row.status or {}).get("uploading"):
            raise HTTPException(409, "The device is already transferring a recording.")
        payload["filename"] = body.filename
    elif body.action == "camera_settings":
        if body.settings is None:
            raise HTTPException(400, "Choose camera settings.")
        payload["settings"] = body.settings.model_dump(exclude_none=True)
    cmd = ESP32Command(id=str(uuid4()), device_id=row.id, request_id=str(body.request_id),
                       action=body.action, payload=payload, expires_at=access.now() + timedelta(seconds=15))
    db.add(cmd)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This command was already submitted. Refresh device status.") from None
    return {"command": access.command_out(cmd)}


@router.post("/devices/{device_id}/view")
def view(device_id: str, body: ViewBody, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.owned(db, user, device_id)
    stopped_stream = bool((row.preview_until and not body.camera) or (row.listen_until and not body.audio))
    if (body.camera or body.audio) and not access.connected(row):
        raise HTTPException(409, "Device offline. Live viewing is unavailable.")
    expires = access.now() + timedelta(seconds=15)
    row.preview_until = expires if body.camera else None
    row.listen_until = expires if body.audio else None
    db.commit()
    if stopped_stream:
        live.clear(row.id)
    return {"expires_at": access.iso(expires)}


@router.get("/devices/{device_id}/frame")
def frame(device_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.owned(db, user, device_id)
    value = live.frame(access.live_key(row)) if access.connected(row) and row.preview_until and row.preview_until > access.now() else None
    return Response(value or b"", status_code=200 if value else 204, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@router.get("/devices/{device_id}/audio")
def audio(device_id: str, after: int = Query(0, ge=0, le=2**53 - 1), db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.owned(db, user, device_id)
    active = access.connected(row) and row.listen_until and row.listen_until > access.now()
    value, seq = live.audio(access.live_key(row), after) if active else (b"", after)
    return Response(value, status_code=200 if value else 204, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Audio-Sequence": str(seq)})


@router.get("/media")
def media(device_id: str | None = None, offset: int = Query(0, ge=0, le=100000),
          limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), user: User = Depends(require_user)):
    access.personal(user)
    query = db.query(ESP32Media).filter_by(org_id=user.org_id, user_id=user.id)
    if device_id:
        access.owned(db, user, device_id)
        query = query.filter_by(device_id=access.identifier(device_id))
    rows = query.order_by(ESP32Media.created_at.desc()).offset(offset).limit(limit).all()
    items = []
    for row in rows:
        doc = db.query(MeetingDocument.status).filter_by(id=row.document_id, org_id=user.org_id, user_id=user.id).first() if row.document_id else None
        items.append({"id": row.id, "device_id": row.device_id, "kind": row.kind, "filename": row.filename,
                      "size": row.size, "state": row.state, "created_at": access.iso(row.created_at),
                      "document_id": row.document_id, "analysis_status": doc[0] if doc else None})
    return {"items": items, "total": query.count(), "offset": offset, "limit": limit}


@router.get("/media/{media_id}/content")
def content(media_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.media_owned(db, user, media_id)
    if row.state != "complete" or not row.generation:
        raise HTTPException(409, "The recording has not finished uploading.")
    try:
        chunks = storage.download(row)
    except storage.DeviceStorageError:
        raise HTTPException(503, "The private recording is temporarily unavailable.") from None
    return StreamingResponse(chunks, media_type=storage.MIMES[row.kind], headers={
        "Content-Disposition": f'attachment; filename="{row.filename}"',
        "Content-Length": str(row.size), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/media/{media_id}/analyze", status_code=202)
def analyze(media_id: str, db: Session = Depends(get_db), user: User = Depends(require_user)):
    row = access.media_owned(db, user, media_id)
    if row.state != "complete" or row.kind != "audio" or not row.generation:
        raise HTTPException(409, "Only completely uploaded WAV recordings can be analyzed.")
    locked = db.execute(update(ESP32Media).where(
        ESP32Media.id == row.id, ESP32Media.document_id.is_(None),
    ).values(state="complete"))
    db.refresh(row)
    if locked.rowcount == 0 and row.document_id:
        doc = db.get(MeetingDocument, row.document_id)
        if doc and doc.org_id == user.org_id and doc.user_id == user.id:
            return {"document_id": doc.id, "status": doc.status}
        raise HTTPException(409, "The previous analysis is unavailable. Keep the saved recording.")
    doc = MeetingDocument(
        org_id=user.org_id, user_id=user.id, transcript_id=generate_transcript_id(),
        meeting_source="esp32_cam", meeting_title=row.filename, participants=[],
        audio_path=f"{storage.PREFIX}{row.object_key}@{row.generation}", status="queued",
    )
    db.add(doc)
    db.flush()
    row.document_id = doc.id
    db.commit()
    logger.info("esp32_analysis_queued org_id=%s document_id=%s", user.org_id, doc.id)
    return {"document_id": doc.id, "status": doc.status}


@router.get("/firmware")
def firmware(user: User = Depends(require_user)):
    directory = Path(__file__).resolve().parents[1] / "connectors" / "esp32"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("concap_cloud.h", "concap_transfer.h", "concap_setup.h", "install.py", "README.md", "PROTOCOL.md"):
            archive.write(directory / name, "concap-esp32/" + name)
    return Response(output.getvalue(), media_type="application/zip",
                    headers={"Cache-Control": "no-store",
                             "Content-Disposition": 'attachment; filename="concap-esp32-firmware-addon.zip"'})
