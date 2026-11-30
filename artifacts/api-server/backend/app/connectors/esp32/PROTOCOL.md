# ESP32-CAM direct USB and Wi-Fi integration

This extends Concap's existing Python/FastAPI and static HTML app. Browser calls
use the existing authenticated `fetch` patch from `/static/auth.js`. No external
URLs, device credentials or signed storage URLs belong in browser storage.

## Browser API: `/api/esp32`

Every device and media request is scoped to the signed-in **user AND workspace**.
Preview accounts can view the UI but cannot pair devices or send commands.
Errors use `{detail: "safe human-readable message"}`.

- `GET /devices` -> `{items: Device[], can_pair: boolean}`
- `POST /devices` with `{name: string(1..80), permission: true}` ->
  `{device: Device, pairing_code: string, expires_at: ISODate}`. The pairing code
  is one-time, expires after ten minutes, and is displayed in memory only.
- `GET /devices/{id}` -> `{device: Device, commands: Command[]}`
- `POST /devices/{id}/pair` with `{permission: true}` -> same pairing response;
  rotates/revokes the old device credential. Confirm the effect before rotating.
- `DELETE /devices/{id}` -> `{ok: true}`. Disconnects/revokes, keeps saved media
  and imported meetings. Does not delete files on the device's SD card.
- `POST /devices/{id}/commands` with
  `{request_id: UUID, action: Action, filename?: string, settings?: Settings}` ->
  `{command: Command}`. Generate request_id with crypto.randomUUID().
  Only queued/acknowledged commands are reported, never assume a successful HTTP
  response means the physical device has already performed the action.
- `POST /devices/{id}/view` with `{camera: boolean, audio: boolean}` -> 
  `{expires_at: ISODate}`. Renew every five seconds while viewing/listening.
  Leases expire after fifteen seconds. Stop both on tab hidden, selection change,
  sign-out or teardown. No recording is started by a preview/listen lease.
- `GET /devices/{id}/frame` -> JPEG bytes, or 204 if no fresh frame. Fetch as an
  authenticated blob and revoke replaced object URLs. Poll about once per second
  only while the user explicitly enabled preview and the tab is visible.
- `GET /devices/{id}/audio?after=N` -> 16kHz mono signed little-endian PCM16 bytes,
  or 204. `X-Audio-Sequence` gives the latest packet included. Listen must start
  on a user gesture to unlock Web Audio; concatenate/schedule AudioBuffers with
  a short bounded queue. This is buffered live audio, not a low-latency call.
- `GET /media?device_id={id}&offset=0&limit=20` ->
  `{items: Media[], total: number, offset: number, limit: number}`.
- `GET /media/{id}/content` -> protected media download; fetch as blob.
- `POST /media/{id}/analyze` -> `{document_id: number, status: string}`.
  Available only for completed WAV audio, idempotent, queues Concap's existing
  meeting transcription/analysis flow. Never analyze merely by opening a file.
- `GET /firmware` -> authenticated ZIP download containing cloud add-on,
  patch utility and one-time setup instructions. No embedded Wi-Fi passwords.

Device:
```
{id: UUID, name, connected: boolean, paired: boolean, last_seen_at: ISODate|null,
 last_synced_at: ISODate|null, revoked: boolean,
 status: {camera: boolean, microphone: boolean, sd: boolean,
          recording_audio: boolean, recording_video: boolean,
          audio_ms: number, video_ms: number, sd_total: number, sd_used: number,
          uploading: boolean, firmware: string,
          files: [{name: string, size: number}], files_truncated: boolean}}
```
Only confirmed device status determines the recording indicator and timers.
Offline controls must be disabled. Refresh status every ~3 seconds when visible.
Commands expire after fifteen seconds rather than unexpectedly starting later.

Command:
```
{id: UUID, action, state: "queued"|"sent"|"succeeded"|"failed"|"expired",
 created_at, expires_at, error_code: string|null}
```
Action: `start_audio`, `stop_audio`, `start_video`, `stop_video`, `start_both`,
`stop_both`, `snapshot`, `refresh_files`, `upload_file`, `camera_settings`.
`upload_file` needs filename from the last SD file listing; it never deletes it.
Settings: `{frame?: "QVGA"|"VGA"|"SVGA", quality?: 4..63,
mirror?: boolean, vflip?: boolean}`.

Media:
```
{id: UUID, device_id: UUID, kind: "audio"|"video"|"snapshot", filename,
 size: number, state: "pending"|"complete", created_at,
 document_id: number|null, analysis_status: string|null}
```
Show pending vs complete honestly; poll the library while an upload is active.
AVI recordings are video-only in the supplied sketch; audio is a separate WAV.
Offer download rather than promising browser AVI playback.

## Page and setup

New `/esp32` page: pair and operate devices; linked from the existing Integrations
page. Preserve Concap's sidebar, navigation, per-workspace app branding, light/dark
theme tokens and authentication conventions. No new login flow or React rewrite.
No permission-listening dialogue: recording commands start immediately after
clicking, so remind the user to obtain permission beforehand. Pairing asks the
user to confirm permission to transfer/process audio and images.

One-time setup: download the add-on ZIP, run its patch utility on the user's local
copy of the supplied sketch (or follow manual instructions), and flash using
Arduino IDE. USB live view works after this flash without Wi-Fi setup or cloud
pairing. For cloud controls, SD uploads and remote access, configure Wi-Fi and
pairing either through the board's local USB Serial Monitor, or through its
phone-friendly setup page (`concap_setup.h`, served at `http://192.168.4.1:8080`
on the board's own fallback hotspot) — same two pieces of information
(Wi-Fi SSID/password, `concap_url`/`pairing_code`), same validation, just
entered through a web form instead of typed JSON. Device administrators give
the hotspot a known password once (`{"hotspot_password":"..."}` over Serial)
so non-technical users can reach that page.
The firmware add-on verifies HTTPS certificates; it does not expose inbound ports
or require port forwarding. Tokens are hashed server-side; the physical device
stores its own credential in NVS, so the device must be physically trusted.
The browser may show/copy this credential-free setup command containing only the
current origin and one-time pairing code:
`{"concap_url":"https://your-published-site","pairing_code":"<one-time code>"}`
Do not collect Wi-Fi passwords in Concap or include sample passwords in UI.
Do not claim flashing or physical-device verification is complete.

## Direct USB live view

The firmware add-on also accepts `{"concap_usb_stream":"start"}` and
`{"concap_usb_stream":"stop"}` over USB CDC serial. Live packets are framed as
`CCAP` + one-byte type + uint32 little-endian payload length + payload. Type 1
is JPEG (max 512 KiB), type 2 is 16 kHz mono PCM16 little-endian (max 8 KiB),
and type 3 is a short JSON camera/microphone status (max 256 bytes). The browser
validates packet type, size, image markers and audio alignment before rendering.
USB streaming is local to the open browser tab; it does not pair, record, upload
or save media. It requires a user-selected USB serial port in a supported desktop
browser and stops when the tab hides or the port disconnects.
The firmware must be built with USB CDC enabled (for XIAO ESP32S3, Arduino IDE
**USB CDC On Boot: Enabled**) so `Serial` uses the native USB port.

## Device API: `/api/esp32-agent`

Enroll is single-use pairing-code authenticated. Other calls use a scoped device
Bearer token, never a user's login token. Commands are allowlisted and acknowledged.
Poll: status and acknowledgement in, one command and short preview leases out.
Live JPEG and PCM are bounded ephemeral data; saved media uses private App Storage.
Upload initialization returns a scoped GCS resumable-upload URL directly to the
device; media bytes go to storage, not through the application upload endpoint.
Completion validates the stored bytes/checksum and retains SD originals.
