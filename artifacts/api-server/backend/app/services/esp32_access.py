"""Shared identity and serialization boundaries for device and browser routes."""
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import ESP32Command, ESP32Device, ESP32Media, User
from ..routers.auth import is_preview_user


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def personal(user):
    if not user.org_id or not user.is_active or is_preview_user(user):
        raise HTTPException(403, "Sign in to your own Concap account to connect or operate a device.")


def identifier(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(404, "Device or recording not found.") from None


def owned(db, user, device_id):
    personal(user)
    row = db.query(ESP32Device).filter_by(id=identifier(device_id), org_id=user.org_id, user_id=user.id).first()
    if row is None:
        raise HTTPException(404, "Device not found.")
    return row


def media_owned(db, user, media_id):
    personal(user)
    row = db.query(ESP32Media).filter_by(id=identifier(media_id), org_id=user.org_id, user_id=user.id).first()
    if row is None:
        raise HTTPException(404, "Recording not found.")
    return row


def connected(device):
    return bool(device.token_hash and device.revoked_at is None
                and device.last_seen_at and device.last_seen_at > now() - timedelta(seconds=15))


def device_out(device):
    # Never include hashes, pairing nonces, hardware IDs or storage keys.
    return {"id": device.id, "name": device.name, "connected": connected(device),
            "paired": bool(device.token_hash), "revoked": bool(device.revoked_at),
            "last_seen_at": iso(device.last_seen_at), "last_synced_at": iso(device.last_synced_at),
            "status": device.status or {}}


def expire_commands(db, device_id):
    db.execute(update(ESP32Command).where(
        ESP32Command.device_id == device_id,
        ESP32Command.state.in_(("queued", "sent")), ESP32Command.expires_at <= now(),
    ).values(state="expired", error_code="command_expired"))


def command_out(command):
    return {"id": command.id, "action": command.action, "state": command.state,
            "error_code": command.error_code, "created_at": iso(command.created_at),
            "expires_at": iso(command.expires_at)}


def device_auth(request: Request, db: Session = Depends(get_db)):
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer ccesp_") or len(header) > 100:
        raise HTTPException(401, "A valid device credential is required.")
    row = db.query(ESP32Device).join(User, User.id == ESP32Device.user_id).filter(
        ESP32Device.token_hash == digest(header[7:]), ESP32Device.revoked_at.is_(None),
        User.is_active.is_(True), User.org_id == ESP32Device.org_id,
    ).first()
    if row is None:
        raise HTTPException(401, "The device was disconnected. Pair it again from Concap.")
    # Do not return a mutable/expiring ORM identity: a long transfer must never
    # accidentally adopt a new token/version after another request re-pairs it.
    return DeviceIdentity(
        id=row.id, org_id=row.org_id, user_id=row.user_id, token_hash=row.token_hash,
        credential_version=row.credential_version, preview_until=row.preview_until,
        listen_until=row.listen_until,
    )


@dataclass(frozen=True)
class DeviceIdentity:
    id: str
    org_id: int
    user_id: int
    token_hash: str
    credential_version: int
    preview_until: datetime | None
    listen_until: datetime | None


def live_key(device):
    return f"{device.id}:{device.credential_version}"
