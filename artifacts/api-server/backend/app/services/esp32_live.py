"""Small, expiring, in-memory buffers. Live viewing never saves media."""
from collections import deque
from threading import Lock
from time import monotonic, time

_lock = Lock()
_buffers = {}
MAX_DEVICES = 32
MAX_JPEG = 512 * 1024
MAX_PCM = 64000
TTL = 10
_sequence = int(time() * 1000) * 1000


def _get(device_id, create=False):
    now = monotonic()
    for key in list(_buffers):
        if now - _buffers[key]["seen"] > TTL:
            del _buffers[key]
    if device_id not in _buffers and create:
        if len(_buffers) >= MAX_DEVICES:
            oldest = min(_buffers, key=lambda k: _buffers[k]["seen"])
            del _buffers[oldest]
        _buffers[device_id] = {"seen": now, "frame": None, "audio": deque(maxlen=8)}
    return _buffers.get(device_id)


def clear(device_id):
    with _lock:
        for key in list(_buffers):
            if key == device_id or key.startswith(device_id + ":"):
                del _buffers[key]


def put(device_id, kind, payload):
    global _sequence
    with _lock:
        value = _get(device_id, True)
        value["seen"] = monotonic()
        _sequence += 1
        if kind == "frame":
            value["frame"] = (_sequence, monotonic(), payload)
        else:
            value["audio"].append((_sequence, monotonic(), payload))


def frame(device_id):
    with _lock:
        value = _get(device_id)
        entry = value["frame"] if value else None
        return entry[2] if entry and monotonic() - entry[1] < TTL else None


def audio(device_id, after):
    with _lock:
        value = _get(device_id)
        entries = [v for v in value["audio"] if v[0] > after and monotonic() - v[1] < TTL] if value else []
        # Bounded batches also bound browser decoding and playback latency.
        entries = entries[-2:]
        return (b"".join(v[2] for v in entries), entries[-1][0]) if entries else (b"", after)
