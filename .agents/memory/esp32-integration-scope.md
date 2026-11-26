---
name: ESP32 integration scope
description: Approved ESP32-CAM product scope and connection method
---

The ESP32-CAM integration must include audio, camera and live controls. Keep
direct Wi-Fi for cloud controls, SD uploads and remote access, and provide direct
USB serial for simpler in-tab live camera/microphone viewing. USB live view is
not saved and requires a one-time firmware update and a supported desktop browser.
Do not require a nearby-computer relay.

**Why:** The user already operated the recorder separately using Arduino IDE
and wants to use it through Concap. They selected audio, camera and live controls,
then approved adding USB alongside Wi-Fi to simplify live viewing without losing
cloud functionality.

**How to apply:** Preserve the recorder's local controls and SD originals while
adding remote capabilities. USB viewing is browser-local only; keep permission
explicit, make port selection user-initiated, bound and validate serial frames,
and stop on hide/disconnect. Distinguish a queued command from device-confirmed
state and software/simulator verification from an actual physical-board test.
