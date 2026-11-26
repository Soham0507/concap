"""Offline protocol simulator, isolation, transfer and source-packaging checks."""
import hashlib
import importlib.util
import io
import json
import wave
import zipfile
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import ESP32Command, ESP32Device, ESP32Media, MeetingDocument, Organization, User
from app.routers import auth, esp32, esp32_agent
from app.services import esp32_access as access, esp32_live as live, esp32_storage as storage

PREFIX = "/api/esp32"
AGENT = "/api/esp32-agent"
STATUS = {"camera": True, "microphone": True, "sd": True, "recording_audio": False,
          "recording_video": False, "files": [{"name": "aud_1.wav", "size": 364}]}


@pytest.fixture
def sim(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=True)()
    org = Organization(name="Device test", org_type="company")
    other = Organization(name="Other test", org_type="company")
    db.add_all([org, other]); db.flush()
    user = User(org_id=org.id, email="device@example.test", password_hash="synthetic", role="member")
    colleague = User(org_id=org.id, email="colleague@example.test", password_hash="synthetic", role="owner")
    outsider = User(org_id=other.id, email="outsider@example.test", password_hash="synthetic", role="owner")
    db.add_all([user, colleague, outsider]); db.commit()
    state = {"user": user}
    def signed_in():
        if state["user"] is None:
            raise HTTPException(401, "Sign in required.")
        return state["user"]
    app = FastAPI()
    app.include_router(esp32.router, dependencies=[Depends(auth.require_user)])
    app.include_router(esp32_agent.router)
    app.dependency_overrides[auth.require_user] = signed_in
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(storage, "_root", lambda: ("test-bucket", "private"))
    def missing(*args):
        raise storage.DeviceStorageError("not yet uploaded")
    monkeypatch.setattr(storage, "metadata", missing)
    monkeypatch.setattr(storage, "begin_upload", lambda row: "https://storage.googleapis.com/upload/synthetic")
    client = TestClient(app)
    yield {"client": client, "db": db, "state": state, "user": user,
           "colleague": colleague, "outsider": outsider, "org": org}
    client.close(); db.close(); engine.dispose()


def pair(sim, name="Test camera"):
    client = sim["client"]
    result = client.post(PREFIX + "/devices", json={"name": name, "permission": True})
    assert result.status_code == 201
    data = result.json()
    enrolled = client.post(AGENT + "/enroll", json={
        "pairing_code": data["pairing_code"], "hardware_id": "a" * 64, "firmware": "simulator-1",
    })
    assert enrolled.status_code == 200
    token = enrolled.json()["token"]
    headers = {"Authorization": "Bearer " + token}
    poll = client.post(AGENT + "/poll", headers=headers, json={"status": STATUS})
    assert poll.status_code == 200
    return data["device"]["id"], headers, data["pairing_code"]


def queue(sim, device_id, action, **values):
    return sim["client"].post(PREFIX + f"/devices/{device_id}/commands",
                              json={"request_id": str(uuid4()), "action": action, **values})


def init_upload(sim, device_id, headers):
    body = {"name": "aud_1.wav", "size": 364, "kind": "audio", "sha256": "b" * 64}
    response = sim["client"].post(AGENT + "/uploads/init", headers=headers, json=body)
    assert response.status_code == 200
    return response.json()["media_id"], body


def test_single_use_pairing_hashes_credential_and_hides_it_from_browser(sim):
    device_id, headers, code = pair(sim)
    client, db = sim["client"], sim["db"]
    row = db.get(ESP32Device, device_id)
    assert row.pairing_hash is None and row.token_hash == access.digest(headers["Authorization"][7:])
    replay = client.post(AGENT + "/enroll", json={"pairing_code": code, "hardware_id": "a" * 64, "firmware": "sim"})
    assert replay.status_code == 400
    for path in ("/devices", f"/devices/{device_id}"):
        text = client.get(PREFIX + path).text
        assert "ccesp_" not in text and "token_hash" not in text and "pairing_hash" not in text
    assert client.post(AGENT + "/poll", json={"status": STATUS}).status_code == 401
    sim["state"]["user"] = None
    assert client.get(PREFIX + "/devices", headers=headers).status_code == 401


def test_expired_pairing_and_preview_pairing_are_rejected(sim):
    client, db = sim["client"], sim["db"]
    result = client.post(PREFIX + "/devices", json={"name": "Camera", "permission": True}).json()
    row = db.get(ESP32Device, result["device"]["id"])
    row.pairing_expires_at = access.now() - timedelta(seconds=1); db.commit()
    assert client.post(AGENT + "/enroll", json={"pairing_code": result["pairing_code"], "hardware_id": "a" * 64, "firmware": "sim"}).status_code == 400
    sim["user"].password_hash = auth._PREVIEW_PASSWORD_MARKER; db.commit()
    assert client.get(PREFIX + "/devices").json() == {"items": [], "can_pair": False}
    assert client.post(PREFIX + "/devices", json={"name": "Camera", "permission": True}).status_code == 403
    assert client.get(PREFIX + "/firmware").status_code == 200


@pytest.mark.parametrize("identity", ["colleague", "outsider"])
def test_devices_and_media_are_private_to_user_and_workspace(sim, identity):
    device_id, headers, _ = pair(sim)
    media_id, _ = init_upload(sim, device_id, headers)
    sim["state"]["user"] = sim[identity]
    client = sim["client"]
    assert client.get(PREFIX + "/devices").json()["items"] == []
    for path in (f"/devices/{device_id}", f"/devices/{device_id}/frame",
                 f"/devices/{device_id}/audio", f"/media/{media_id}/content"):
        assert client.get(PREFIX + path).status_code == 404
    assert queue(sim, device_id, "start_audio").status_code == 404
    assert client.post(PREFIX + f"/media/{media_id}/analyze").status_code == 404


def test_command_acknowledgement_and_confirmed_state_are_distinct(sim):
    device_id, headers, _ = pair(sim)
    client, db = sim["client"], sim["db"]
    request_id = str(uuid4())
    payload = {"request_id": request_id, "action": "start_audio"}
    first = client.post(PREFIX + f"/devices/{device_id}/commands", json=payload)
    assert first.status_code == 202 and first.json()["command"]["state"] == "queued"
    assert client.post(PREFIX + f"/devices/{device_id}/commands", json=payload).json() == first.json()
    assert db.query(ESP32Command).count() == 1
    assert not client.get(PREFIX + f"/devices/{device_id}").json()["device"]["status"]["recording_audio"]
    sent = client.post(AGENT + "/poll", headers=headers, json={"status": STATUS}).json()["command"]
    assert sent["id"] == first.json()["command"]["id"]
    new_status = {**STATUS, "recording_audio": True, "audio_ms": 1000}
    result = client.post(AGENT + "/poll", headers=headers, json={
        "status": new_status, "ack": {"id": sent["id"], "ok": True},
    })
    assert result.json()["command"] is None
    browser = client.get(PREFIX + f"/devices/{device_id}").json()
    assert browser["device"]["status"]["recording_audio"]
    assert browser["commands"][0]["state"] == "succeeded"


def test_offline_commands_and_stale_commands_cannot_start_later(sim):
    device_id, headers, _ = pair(sim)
    client, db = sim["client"], sim["db"]
    assert queue(sim, device_id, "start_audio").status_code == 202
    cmd = db.query(ESP32Command).first()
    cmd.expires_at = access.now() - timedelta(seconds=1); db.commit()
    response = client.post(AGENT + "/poll", headers=headers, json={"status": STATUS}).json()
    assert response["command"] is None
    assert client.get(PREFIX + f"/devices/{device_id}").json()["commands"][0]["state"] == "expired"
    row = db.get(ESP32Device, device_id)
    row.last_seen_at = access.now() - timedelta(minutes=1); db.commit()
    assert queue(sim, device_id, "start_audio").status_code == 409
    assert db.query(ESP32Command).count() == 1


def test_repair_and_disconnect_revoke_old_credentials_and_queued_commands(sim):
    device_id, headers, _ = pair(sim)
    client, db = sim["client"], sim["db"]
    queue(sim, device_id, "start_both")
    result = client.post(PREFIX + f"/devices/{device_id}/pair", json={"permission": True})
    assert result.status_code == 200
    assert client.post(AGENT + "/poll", headers=headers, json={"status": STATUS}).status_code == 401
    assert db.query(ESP32Command).first().state == "expired"
    assert client.delete(PREFIX + f"/devices/{device_id}").status_code == 200
    assert client.post(AGENT + "/enroll", json={
        "pairing_code": result.json()["pairing_code"], "hardware_id": "a" * 64, "firmware": "sim",
    }).status_code == 400


def test_live_media_requires_active_viewer_and_expires_without_saving(sim, monkeypatch):
    device_id, headers, _ = pair(sim)
    client, db = sim["client"], sim["db"]
    frame = b"\xff\xd8synthetic_frame\xff\xd9"
    assert client.post(AGENT + "/frame", headers=headers, content=frame).status_code == 409
    assert client.post(PREFIX + f"/devices/{device_id}/view", json={"camera": True, "audio": True}).status_code == 200
    assert client.post(AGENT + "/frame", headers=headers, content=frame).status_code == 200
    assert client.get(PREFIX + f"/devices/{device_id}/frame").content == frame
    assert client.post(AGENT + "/audio", headers=headers, content=b"\x00\x01" * 64).status_code == 200
    result = client.get(PREFIX + f"/devices/{device_id}/audio")
    assert result.status_code == 200 and len(result.content) == 128
    assert client.get(PREFIX + f"/devices/{device_id}/audio?after=" + result.headers["X-Audio-Sequence"]).status_code == 204
    assert db.query(ESP32Media).count() == 0
    row = db.get(ESP32Device, device_id)
    row.preview_until = row.listen_until = access.now() - timedelta(seconds=1); db.commit()
    assert client.get(PREFIX + f"/devices/{device_id}/frame").status_code == 204
    assert client.post(AGENT + "/audio", headers=headers, content=b"\x00\x01").status_code == 409
    assert client.post(PREFIX + f"/devices/{device_id}/view", json={"camera": False, "audio": False}).status_code == 200


def test_invalid_packets_paths_commands_and_sizes_are_rejected(sim):
    device_id, headers, _ = pair(sim)
    client = sim["client"]
    assert queue(sim, device_id, "delete_all").status_code == 422
    assert queue(sim, device_id, "upload_file", filename="../../outside.wav").status_code == 400
    assert queue(sim, device_id, "camera_settings", settings={"quality": 100}).status_code == 422
    assert client.post(AGENT + "/poll", headers=headers, json={
        "status": {**STATUS, "files": [{"name": "../secret", "size": 10}]},
    }).status_code == 400
    assert client.post(AGENT + "/poll", headers=headers, content=b"x" * 65537).status_code == 413
    client.post(PREFIX + f"/devices/{device_id}/view", json={"camera": True, "audio": True})
    assert client.post(AGENT + "/audio", headers=headers, content=b"x").status_code == 400
    assert client.post(AGENT + "/frame", headers=headers, content=b"x" * (live.MAX_JPEG + 1)).status_code == 413
    assert client.post(AGENT + "/uploads/init", headers=headers, json={
        "name": "aud.wav", "kind": "audio", "size": storage.LIMITS["audio"] + 1, "sha256": "b" * 64,
    }).status_code == 400


def test_transfer_is_saved_only_after_verification_and_analysis_is_explicit(sim, monkeypatch):
    device_id, headers, _ = pair(sim)
    client, db = sim["client"], sim["db"]
    media_id, body = init_upload(sim, device_id, headers)
    assert db.query(MeetingDocument).count() == 0
    assert client.post(PREFIX + f"/media/{media_id}/analyze").status_code == 409
    monkeypatch.setattr(storage, "verify_upload", lambda media: "123456789")
    result = client.post(AGENT + f"/uploads/{media_id}/complete", headers=headers)
    assert result.status_code == 200 and result.json()["complete"]
    duplicate = client.post(AGENT + "/uploads/init", headers=headers, json=body)
    assert duplicate.json() == {"media_id": media_id, "complete": True}
    assert db.query(ESP32Media).count() == 1 and db.query(MeetingDocument).count() == 0
    first = client.post(PREFIX + f"/media/{media_id}/analyze")
    second = client.post(PREFIX + f"/media/{media_id}/analyze")
    assert first.status_code == 202 and second.json() == first.json()
    assert db.query(MeetingDocument).count() == 1
    doc = db.query(MeetingDocument).one()
    assert doc.audio_path.startswith(storage.PREFIX) and doc.status == "queued"
    assert doc.user_id == sim["user"].id and doc.org_id == sim["user"].org_id
    assert client.delete(PREFIX + f"/devices/{device_id}").status_code == 200
    assert client.get(PREFIX + "/media").json()["items"][0]["state"] == "complete"


def test_verification_failure_never_publishes_or_analyzes_partial_file(sim, monkeypatch, caplog):
    device_id, headers, _ = pair(sim)
    media_id, _ = init_upload(sim, device_id, headers)
    def fail(media):
        raise storage.DeviceStorageError("PRIVATE_FILE_OR_PROVIDER_MESSAGE")
    monkeypatch.setattr(storage, "verify_upload", fail)
    response = sim["client"].post(AGENT + f"/uploads/{media_id}/complete", headers=headers)
    assert response.status_code == 503
    assert "PRIVATE_FILE_OR_PROVIDER_MESSAGE" not in response.text + caplog.text
    assert sim["db"].get(ESP32Media, media_id).state == "pending"
    assert sim["db"].query(MeetingDocument).count() == 0


@pytest.mark.parametrize("operation", ["disconnect", "repair"])
def test_rotation_during_long_verification_cannot_adopt_new_credentials(sim, monkeypatch, operation):
    device_id, headers, _ = pair(sim)
    media_id, _ = init_upload(sim, device_id, headers)
    db = sim["db"]
    def rotate(media):
        row = db.get(ESP32Device, device_id)
        row.token_hash = access.digest("a-different-device-token")
        row.credential_version += 1
        row.revoked_at = access.now() if operation == "disconnect" else None
        db.commit()
        return "123"
    monkeypatch.setattr(storage, "verify_upload", rotate)
    response = sim["client"].post(AGENT + f"/uploads/{media_id}/complete", headers=headers)
    assert response.status_code == 401
    assert db.get(ESP32Media, media_id).state == "pending"


def test_verification_concurrency_is_bounded_and_busy_claim_is_released(sim, monkeypatch):
    device_id, headers, _ = pair(sim)
    media_id, _ = init_upload(sim, device_id, headers)
    from threading import BoundedSemaphore
    slots = BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(esp32_agent, "_verification_slots", slots)
    response = sim["client"].post(AGENT + f"/uploads/{media_id}/complete", headers=headers)
    assert response.status_code == 429
    assert sim["db"].get(ESP32Media, media_id).verification_started_at is None
    slots.release()
    monkeypatch.setattr(storage, "verify_upload", lambda media: "123")
    assert sim["client"].post(AGENT + f"/uploads/{media_id}/complete", headers=headers).status_code == 200


def test_assistant_sees_only_own_device_metadata_without_any_hardware_authority(sim):
    from app.services import chatbot_data
    device_id, headers, _ = pair(sim)
    state = chatbot_data._integrations(sim["db"], sim["user"])["records"][0]["esp32"]
    assert state["devices"][0]["id"] == device_id
    assert state["devices"][0]["paired"]
    serialized = json.dumps(state)
    assert headers["Authorization"][7:] not in serialized and "token_hash" not in serialized
    other = chatbot_data._integrations(sim["db"], sim["colleague"])["records"][0]["esp32"]
    assert other["devices"] == []


def test_format_and_checksum_validation_for_actual_wav(tmp_path):
    path = tmp_path / "recording.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
        wav.writeframes(b"\x00\x01" * 160)
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    storage.verify_file(path, "audio", path.stat().st_size, checksum)
    with pytest.raises(storage.DeviceStorageError):
        storage.verify_file(path, "audio", path.stat().st_size, "0" * 64)
    path.write_bytes(b"not audio")
    with pytest.raises(storage.DeviceStorageError):
        storage.verify_file(path, "audio", path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())


def test_storage_urls_never_allow_other_users_paths(monkeypatch):
    monkeypatch.setattr(storage, "_root", lambda: ("test-bucket", "private"))
    for key in ("private/esp32/9/8/" + "a" * 32 + ".wav", "../other",
                "https://example.com/file.wav", "private/esp32/1/2/../private.wav"):
        with pytest.raises(storage.DeviceStorageError):
            storage._url(1, 2, key)


def test_video_probe_rejects_playlists_and_disables_network_protocols(tmp_path, monkeypatch):
    path = tmp_path / "recording.avi"
    path.write_bytes(b"#EXTM3U\nhttp://untrusted.invalid/video")
    calls = []
    monkeypatch.setattr(storage.subprocess, "run", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(storage.DeviceStorageError):
        storage.verify_file(path, "video", path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    assert calls == []
    path.write_bytes(b"RIFF\x00\x00\x00\x00AVI " + b"\x00" * 32)
    from types import SimpleNamespace
    def probe(command, **kwargs):
        assert command[command.index("-protocol_whitelist") + 1] == "file"
        assert command[command.index("-f") + 1] == "avi"
        return SimpleNamespace(stdout=b'{"streams":[{"codec_name":"mjpeg","codec_type":"video","width":320,"height":240}]}')
    monkeypatch.setattr(storage.subprocess, "run", probe)
    storage.verify_file(path, "video", path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())


def test_live_buffers_have_hard_limits_and_clear_all_credential_versions():
    for i in range(live.MAX_DEVICES + 3):
        live.put(f"fake-{i}:1", "frame", b"frame")
    assert len(live._buffers) <= live.MAX_DEVICES
    for i in range(20):
        live.put("demo:1", "audio", b"\x00\x01")
    assert len(live._buffers["demo:1"]["audio"]) == 8
    live.put("demo:2", "frame", b"new")
    live.clear("demo")
    assert live.frame("demo:1") is None and live.frame("demo:2") is None


def test_firmware_bundle_has_no_account_specific_credentials(sim):
    response = sim["client"].get(PREFIX + "/firmware")
    assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert len(names) == 5 and all(n.startswith("concap-esp32/") for n in names)
        cloud = archive.read("concap-esp32/concap_cloud.h").decode()
        assert "useBuiltinCACertBundle()" in cloud
        assert 'setInsecure();' not in cloud
        assert "device" not in response.headers.get("Authorization", "")


def test_installer_strips_embedded_passwords_and_preserves_original():
    path = Path(esp32.__file__).parents[1] / "connectors/esp32/install.py"
    spec = importlib.util.spec_from_file_location("esp32_installer_test", path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    source = """
#define WIFI_SSID "PRIVATE_NETWORK"
#define WIFI_PASS "PRIVATE_WIFI_PASSWORD"
#define AP_PASS "PRIVATE_HOTSPOT_PASSWORD"
#define AP_SSID "PRIVATE_HOTSPOT_NAME"
void setup() { startServers(); }
void loop() { delay(1000); }
static void audioTask(void *) { size_t bytes = cnt * 2; }
static void videoTask(void *) { bool ok = avi.addFrame(fb->buf, fb->len); }
static esp_err_t h_rec(httpd_req_t *r) { return 0; }
static esp_err_t h_cam(httpd_req_t *r) { return 0; }
static esp_err_t h_snap(httpd_req_t *r) { return 0; }
static esp_err_t h_autotune(httpd_req_t *r) { return 0; }
"""
    updated = module.patch(source)
    assert "PRIVATE_" not in updated
    assert "PRIVATE_WIFI_PASSWORD" in source
    assert "concapPrepare();" in updated and "concapBegin();" in updated
    assert updated.count("ConcapControlGuard concapGuard;") == 4
    assert '#include "concap_cloud.h"' in updated
    assert "concapAudioSamples(reinterpret_cast<const uint8_t *>(buf), bytes);" in updated
    assert "concapVideoFrame(fb->buf, fb->len);" in updated
    with pytest.raises(ValueError):
        module.patch(updated)
