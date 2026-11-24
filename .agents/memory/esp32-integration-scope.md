---
name: ESP32 integration scope
description: Approved ESP32-CAM product scope and connection method
---

The ESP32-CAM integration must include audio, camera and live controls, with
direct Wi-Fi connectivity to Concap. Do not reduce it to manual file uploads or
require a nearby-computer relay.

**Why:** The user already operated the recorder separately using Arduino IDE
and wants to use it through Concap. They explicitly selected the full feature
scope and direct Wi-Fi over the proposed computer-connector alternative.

**How to apply:** Preserve the recorder's local controls and SD originals while
adding remote capabilities. Distinguish a queued command from device-confirmed
state and software/simulator verification from an actual physical-board test.
