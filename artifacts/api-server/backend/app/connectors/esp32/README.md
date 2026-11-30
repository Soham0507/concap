# Concap ESP32-CAM — direct USB and Wi-Fi

This add-on targets the uploaded **ESP32-S3 Cam Recorder** sketch, configured for
the Seeed XIAO ESP32S3 Sense with its camera, microphone and SD card. It preserves
the selected board's existing pin map and local recorder. Other ESP32-CAM boards
are not automatically compatible: an original ESP32 without an S3/PDM microphone
is not a drop-in substitute.

## What it adds

- Outbound HTTPS pairing, status updates and acknowledged start/stop controls.
- Audio recording, video recording, both together, camera settings and snapshots.
- Camera preview (periodic JPEG frames, not high-frame-rate video calling).
- Buffered 16 kHz mono live microphone listening while explicitly enabled.
- Direct USB live camera and microphone streaming to the website over USB serial.
- SD file listing and manual, checksum-verified cloud transfers.
- JPEG snapshots captured remotely are copied to private storage automatically.
- Completed audio can be explicitly submitted for transcription and meeting
  analysis from Concap. Video is MJPEG AVI without an audio track; its sound is
  stored separately in WAV, exactly as in the original sketch.

The application never deletes SD originals. Preview/listening do not start SD
recording. Record starts without an automatic spoken-permission check; get
permission before using recording, streaming or cloud transfer.

## One-time setup

You need the original `.ino`, this extracted download, **Python 3** for the local
patch utility, and Arduino IDE with **esp32 by Espressif Systems 3.3.12 or newer
(3.x)** and **ArduinoJson 7** installed. That core version provides the built-in
CA bundle used for HTTPS verification; do not remove the version check or use
`setInsecure()` to work around certificate problems.

1. In a terminal in this extracted folder, run:
   ```
   python install.py "/path/to/your/original_recorder.ino"
   ```
   On Windows, `py install.py "C:\path\original_recorder.ino"` also works when
   Python's launcher is installed. This creates a **separate `ConcapESP32`
   folder**, never edits the original, and refuses to overwrite a nonempty folder.
   It removes the original hardcoded network credentials from the new sketch.
   Original files or secrets are not sent to Concap by this utility.
2. Open `ConcapESP32/ConcapESP32.ino` in Arduino IDE. Select the same correct board,
   USB port and flash settings that worked for your existing recorder. For XIAO
  ESP32S3 Sense enable **OPI PSRAM** and **USB CDC On Boot**, and select a
  partition with enough app space (for example Huge APP). Do not change the pin
  map unless your board differs.
3. Compile and upload once. **USB live viewing works without Wi-Fi setup or
   pairing** after this flash. To add cloud controls and SD-card uploads, continue
   with optional Wi-Fi setup, using either the phone-friendly form below or the
   USB Serial Monitor further down. Both end in the same "Concap paired" state.

## Simple Wi-Fi + pairing setup (no computer, no Arduino IDE)

Meant for a non-technical person setting a device up at a venue. One thing
must be done ahead of time by whoever flashes the boards:

- **Before shipping/handing out a device**, give its local hotspot a password
  you can tell people, by sending one line through USB Serial Monitor once:
  ```
  {"hotspot_password":"<a password you choose, 8-63 characters>"}
  ```
  Restart the board to use it, and write that password (and the hotspot name,
  **Concap-ESP32**) on the device or in its instructions. Skip this and the
  hotspot keeps a random password nobody can read back.

From then on, anyone can set the device up:

1. Power on the board. If it has no Wi-Fi saved yet (or can't reach the one it
   has), it offers its own Wi-Fi network, **Concap-ESP32**.
2. On a phone or laptop, join that Wi-Fi network using the password from
   above, then open **`http://192.168.4.1:8080`** in a browser.
3. On Concap, visit **Integrations → ESP32-CAM → Open device controls**,
   sign in, add a device, confirm permission, and copy the one-time setup
   code shown there.
4. On the device's setup page, enter the venue's Wi-Fi name and password,
   paste the copied setup code, and tap **Save and restart**. The board
   restarts, joins that Wi-Fi, and pairs itself — no further steps.
5. Wait for **Online** on Concap's ESP32-CAM page. A phone or computer is no
   longer needed for everyday use.

This page is served over the device's own local network only, the same trust
boundary as its existing local recorder UI — never over the internet.

## USB Serial Monitor setup (alternative)

Prefer typing JSON directly, or setting Wi-Fi and pairing as two separate
steps? In USB Serial Monitor select **115200 baud** and a newline line
ending.

1. Configure Wi-Fi using one JSON line:
   ```
   {"wifi_ssid":"<your Wi-Fi name>","wifi_password":"<your Wi-Fi password>"}
   ```
   Enter real values **only on your own computer's private USB Serial Monitor**,
   not in Concap, chat, screenshots or source control. The board saves its settings
   locally and restarts. Setup values are not echoed by this add-on.
2. For cloud controls, visit **Integrations → ESP32-CAM → Open device controls** on Concap. Sign into
   your own account, add a device and confirm permission to transfer/process its
   audio and images. Copy the one-time setup line shown there and send it through
   USB Serial Monitor:
   ```
   {"concap_url":"https://<your-published-site>","pairing_code":"<one-time code>"}
   ```
   Use your actual HTTPS site **origin**, with no path, query or port-forwarding.
   Pairing codes expire after ten minutes and work only once. The device must
   have internet access for certificate verification and NTP time.
3. Wait for "Concap paired" in Serial Monitor and **Online** on the site. A USB
   computer is no longer needed for everyday use; the board still needs power,
   Wi-Fi and internet.

If you pair against a development preview, it must remain running and reachable.
For everyday use, publish Concap and pair against that site's URL.

## Use from Concap

- **Direct USB live view:** plug the flashed board into the computer, close
  Arduino Serial Monitor, open **Integrations → ESP32-CAM**, confirm permission
  and choose **Connect USB for live view**. The browser asks which USB serial
  port to open; select the board. This live view does not require Wi-Fi or cloud
  pairing and does not record or save the feed. It requires a secure site and
  desktop Chrome or Edge with Web Serial support. Disconnect from the page before
  unplugging the board.
- Select your device, confirm camera/microphone/SD status, then start and stop
  audio/video as needed. The UI shows recording only after the board reports it.
- Explicitly enable camera preview or live listening. Viewing leases stop when
  the tab is hidden and expire after fifteen seconds without renewal. Live
  buffers expire and are not written to cloud storage. Wi-Fi preview is periodic
  JPEG with buffered audio. USB preview is low-rate JPEG with buffered audio;
  neither mode is a full-rate video-call service.
- Refresh the SD list after recording. Choose **Upload** for a completed file,
  then wait for **Saved** in the cloud library. Transferring a file currently
  being recorded is rejected. Snapshots are saved on SD before their cloud
  transfer starts. A successfully acknowledged upload command means the board
  started the transfer, not that cloud verification has finished.
- Use **Analyze** on saved WAV audio to queue transcript and meeting analysis.
  Processing requires Concap's existing transcription/AI configuration. Read
  the resulting meeting or download retained media when complete.
- Limits: audio 500 MB, AVI 1 GB, snapshots 2 MB; live JPEG frames 512 KB.
  Only the first 100 SD filenames are listed per refresh. Older files beyond
  that list remain accessible through the original local device UI.

## Disconnection and retries

- An internet interruption does **not** stop an SD recording already running.
  If Concap shows Offline, use the local device controls to stop it.
- Commands expire after fifteen seconds and do not silently start when the board
  reconnects much later. Duplicate command delivery is remembered on the board
  and does not start recording a second time. If power fails while executing a
  command, its result can be unknown; inspect the board's confirmed status.
- Disconnect/re-pair revokes cloud access, not the physical recording currently
  running. Stop first while online, or use local controls.
- Failed/partial transfers retain their SD file. Repeating Upload for the same
  filename and checksum resumes completion or retries the transfer without
  duplicating a saved recording or its analysis. Do not remove the SD copy until
  the website confirms Saved. At most eight uncompleted transfers are allowed;
  retry those files before starting more.

## Security and physical-device boundary

The server stores only hashes of device credentials and one-time pairing codes.
Device credentials cannot log into Concap, access another device, alter CRM
records, or submit arbitrary commands. Uploaded media is private and uses scoped,
immutable object generations, size checks, checksums and format verification.
Cloud control uses outbound HTTPS only; do **not** forward device ports 80–82 to
the internet. Your existing local HTTP interface remains a trusted-LAN interface,
not a new internet-authenticated interface.

The board stores Wi-Fi and its scoped credential in **NVS**. Standard Arduino NVS
is not hardware-encrypted by default. Keep the board physically trusted; consider
ESP-IDF secure boot/flash encryption for managed production hardware. Do not claim
this add-on supplies that protection. Revoke a lost board from Concap.

The old hardcoded hotspot password is replaced with a random per-board password.
If you need the fallback hotspot/local UI without router access, set your own
strong hotspot password privately through USB:
```
{"hotspot_password":"<your own password, 8–63 characters>"}
```
Restart to use it. No configured credentials are displayed in the cloud UI or
server logs. If the passwords in your original shared sketch were real, rotate
them; changing a sketch alone does not change your router's password.

## Verification boundary

Server, UI and protocol-simulator checks do not prove the physical board has been
flashed or that all sensors, SD timing, PSRAM and network throughput work together.
After flashing, verify pairing, preview/listen, start/stop for each recording
mode, snapshot, upload, analysis, network loss, restart and disconnect on your
actual hardware. Keep the original local sketch as a rollback copy.

The phone-friendly setup page (`concap_setup.h`, port 8080) has not been
verified on real hardware here either — only read for correctness and checked
against the existing, tested Serial Monitor path it mirrors. Before relying on
it, confirm on an actual board that: the setup page loads over the device's
hotspot, Wi-Fi and a pasted setup code are both applied correctly, the restart
reconnects and pairs on its own, and the page does not interfere with the
existing local recorder UI or USB live view.
