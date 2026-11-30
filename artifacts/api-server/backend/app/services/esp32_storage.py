"""Private immutable device media. Devices upload directly to App Storage."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import wave
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

import certifi

from .private_object_storage import _root, _session

PREFIX = "esp32-object:"
LIMITS = {"audio": 500 * 1024 * 1024, "video": 1024 * 1024 * 1024, "snapshot": 2 * 1024 * 1024}
MIMES = {"audio": "audio/wav", "video": "video/x-msvideo", "snapshot": "image/jpeg"}
EXTENSIONS = {"audio": ".wav", "video": ".avi", "snapshot": ".jpg"}


class DeviceStorageError(Exception):
    pass


def object_key(org_id, user_id, media_id, kind):
    _, prefix = _root()
    return f"{prefix}/esp32/{org_id}/{user_id}/{media_id.replace('-', '')}{EXTENSIONS[kind]}"


def _url(org_id, user_id, key):
    bucket, prefix = _root()
    if not re.fullmatch(re.escape(f"{prefix}/esp32/{org_id}/{user_id}/") + r"[a-f0-9]{32}\.(wav|avi|jpg)", key):
        raise DeviceStorageError("Invalid media object.")
    return f"https://storage.googleapis.com/storage/v1/b/{quote(bucket, safe='')}/o/{quote(key, safe='')}"


def begin_upload(media):
    bucket, _ = _root()
    _url(media.org_id, media.user_id, media.object_key)
    try:
        with _session() as session:
            response = session.post(
                f"https://storage.googleapis.com/upload/storage/v1/b/{quote(bucket, safe='')}/o",
                params={"uploadType": "resumable", "name": media.object_key, "ifGenerationMatch": "0"},
                json={"name": media.object_key, "contentType": MIMES[media.kind]},
                headers={"X-Upload-Content-Type": MIMES[media.kind],
                         "X-Upload-Content-Length": str(media.size)},
                timeout=(5, 20), verify=certifi.where(), allow_redirects=False,
            )
            response.raise_for_status()
            url = response.headers.get("Location", "")
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != "storage.googleapis.com" or not parsed.path.startswith("/upload/"):
                raise DeviceStorageError("Storage returned an invalid upload destination.")
            return url
    except Exception:
        raise DeviceStorageError("Could not prepare private storage. Keep the SD copy and retry.") from None


def metadata(media):
    try:
        with _session() as session:
            response = session.get(_url(media.org_id, media.user_id, media.object_key),
                                   timeout=(5, 20), verify=certifi.where(), allow_redirects=False)
            response.raise_for_status()
            value = response.json()
            generation = str(value.get("generation", ""))
            if (value.get("name") != media.object_key or str(value.get("size")) != str(media.size)
                    or not re.fullmatch(r"\d{1,32}", generation)):
                raise DeviceStorageError("Storage size or identity did not match the recording.")
            return generation
    except Exception:
        raise DeviceStorageError("The complete recording is not available in storage yet. Retry completion.") from None


def _open(org_id, user_id, key, generation):
    if not re.fullmatch(r"\d{1,32}", str(generation)):
        raise DeviceStorageError("Invalid media generation.")
    session = _session()
    try:
        response = session.get(
            _url(org_id, user_id, key), params={"alt": "media", "generation": str(generation)},
            stream=True, timeout=(5, 60), verify=certifi.where(), allow_redirects=False,
        )
        response.raise_for_status()
        if response.status_code != 200:
            raise DeviceStorageError("Unexpected storage response.")
        return session, response
    except Exception:
        session.close()
        raise DeviceStorageError("Could not read the saved media securely.") from None


@contextmanager
def local_file(org_id, user_id, key, generation, maximum):
    with tempfile.TemporaryDirectory(prefix="concap-esp32-") as directory:
        path = Path(directory) / ("recording" + Path(key).suffix)
        session, response = _open(org_id, user_id, key, generation)
        try:
            total = 0
            with path.open("wb") as output:
                for chunk in response.iter_content(65536):
                    total += len(chunk)
                    if total > maximum:
                        raise DeviceStorageError("The saved media exceeds its size limit.")
                    output.write(chunk)
            if total == 0:
                raise DeviceStorageError("The saved media is empty.")
            yield path
        finally:
            response.close()
            session.close()


def verify_file(path, kind, expected_size, expected_sha256):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if path.stat().st_size != expected_size or digest.hexdigest() != expected_sha256:
        raise DeviceStorageError("Recording size or checksum did not match. Keep the SD copy and retry.")
    try:
        if kind == "audio":
            with wave.open(str(path), "rb") as audio:
                if (audio.getnchannels() != 1 or audio.getsampwidth() != 2
                        or audio.getframerate() != 16000 or audio.getnframes() < 1
                        or audio.getcomptype() != "NONE"
                        or audio.getnframes() * 2 > expected_size - 44):
                    raise ValueError("Invalid PCM audio")
        elif kind == "snapshot":
            from PIL import Image
            with Image.open(path) as image:
                if image.format != "JPEG" or image.width * image.height > 12_000_000:
                    raise ValueError("Invalid snapshot")
                image.verify()
        else:
            with path.open("rb") as source:
                header = source.read(12)
            if header[:4] != b"RIFF" or header[8:12] != b"AVI ":
                raise ValueError("Invalid AVI container")
            # Only the local temporary file is probed: no URLs, shell or user flags.
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "avi",
                 "-show_entries", "stream=codec_name,codec_type,width,height",
                 "-of", "json", str(path)], capture_output=True, timeout=20, check=True,
            )
            streams = json.loads(result.stdout).get("streams", [])
            if not streams or any(s.get("codec_name") != "mjpeg" or s.get("codec_type") != "video"
                                  or s.get("width", 0) * s.get("height", 0) > 12_000_000 for s in streams):
                raise ValueError("Invalid device video")
    except Exception:
        raise DeviceStorageError("The recording is not a supported ESP32 WAV, JPEG or MJPEG AVI file.") from None


def verify_upload(media):
    generation = metadata(media)
    with local_file(media.org_id, media.user_id, media.object_key, generation, LIMITS[media.kind]) as path:
        verify_file(path, media.kind, media.size, media.sha256)
    return generation


@contextmanager
def local_audio(org_id, user_id, reference):
    if not reference.startswith(PREFIX):
        raise DeviceStorageError("Invalid audio reference.")
    key, separator, generation = reference[len(PREFIX):].rpartition("@")
    if not separator or not key.endswith(".wav"):
        raise DeviceStorageError("Invalid audio reference.")
    with local_file(org_id, user_id, key, generation, LIMITS["audio"]) as path:
        yield path


def download(media):
    """Open before headers are sent; release upstream resources after streaming."""
    session, response = _open(media.org_id, media.user_id, media.object_key, media.generation)
    def chunks():
        try:
            total = 0
            for chunk in response.iter_content(65536):
                total += len(chunk)
                if total > media.size:
                    raise DeviceStorageError("Stored media size changed.")
                yield chunk
            if total != media.size:
                raise DeviceStorageError("The media download was incomplete.")
        except Exception:
            raise DeviceStorageError("The media download was interrupted.") from None
        finally:
            response.close()
            session.close()
    return chunks()
