#!/usr/bin/env python3
"""Create a separate Concap-enabled sketch; never modify the original."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import shutil

PRELUDE = """// Concap integration prelude: private configuration is stored on the board.
#include <Arduino.h>
#include <FS.h>
#include <ESP_I2S.h>
#include "esp_camera.h"
#include "esp_http_server.h"
#include "freertos/semphr.h"
inline SemaphoreHandle_t concapControlMutex() {
  static SemaphoreHandle_t mutex = nullptr;
  if (!mutex) mutex = xSemaphoreCreateMutex();
  return mutex;
}
struct ConcapControlGuard {
  ConcapControlGuard() { xSemaphoreTake(concapControlMutex(), portMAX_DELAY); }
  ~ConcapControlGuard() { xSemaphoreGive(concapControlMutex()); }
};
void concapPrepare();
void concapBegin();
void concapLoop();
void concapAudioSamples(const uint8_t *, size_t);
void concapVideoFrame(const uint8_t *, size_t);
String concapWifiSsid();
String concapWifiPassword();
String concapHotspotPassword();
"""


def patch(source: str) -> str:
    if 'concap_cloud.h' in source or 'ConcapControlGuard' in source:
        raise ValueError("This sketch already contains Concap integration. Use the untouched original.")
    for symbol, replacement in (
        ("WIFI_SSID", "(concapWifiSsid().c_str())"),
        ("WIFI_PASS", "(concapWifiPassword().c_str())"),
        ("AP_PASS", "(concapHotspotPassword().c_str())"),
        ("AP_SSID", '"Concap-ESP32"'),
    ):
        source, count = re.subn(r"(?m)^[ \t]*#define[ \t]+" + symbol + r"\b[^\n]*",
                                f"#define {symbol} {replacement}", source)
        if count != 1:
            raise ValueError(f"The supported sketch must define {symbol} exactly once.")
    hooks = [
        (r"(void\s+setup\s*\(\s*\)\s*\{)", r"\1\n  concapPrepare();"),
        (r"(void\s+loop\s*\(\s*\)\s*\{)", r"\1\n  concapLoop();"),
        (r"(\bstartServers\(\);)", r"\1\n  concapBegin();"),
        (r"(size_t bytes = cnt \* 2;)", r"\1\n    concapAudioSamples(reinterpret_cast<const uint8_t *>(buf), bytes);"),
        (r"(bool ok = avi\.addFrame\(fb->buf, fb->len\);)", r"\1\n      concapVideoFrame(fb->buf, fb->len);"),
    ]
    for expression, replacement in hooks:
        source, count = re.subn(expression, replacement, source)
        if count != 1:
            raise ValueError("This sketch differs from the supported recorder; a required hook is missing.")
    for handler in ("h_rec", "h_cam", "h_snap", "h_autotune"):
        expression = r"(static esp_err_t " + handler + r"\(httpd_req_t \*r\)\s*\{)"
        source, count = re.subn(expression, r"\1\n  ConcapControlGuard concapGuard;", source)
        if count != 1:
            raise ValueError("The required recorder controls were not found.")
    start = source.index("void loop()")
    source = source[:start] + source[start:].replace("delay(1000);", "delay(20);", 1)
    return PRELUDE + "\n" + source + '\n#include "concap_cloud.h"\n'


def main():
    parser = argparse.ArgumentParser(description="Create a separate Concap-enabled copy of the ESP32-S3 recorder.")
    parser.add_argument("sketch", type=Path, help="Path to your untouched recorder .ino")
    parser.add_argument("--output", type=Path, default=Path("ConcapESP32"), help="New, empty output folder")
    args = parser.parse_args()
    if not args.sketch.is_file() or args.sketch.suffix.lower() != ".ino" or args.sketch.stat().st_size > 2_000_000:
        parser.error("Choose the original .ino sketch, smaller than 2 MB.")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Output must be a new or empty folder. The original will not be overwritten.")
    try:
        updated = patch(args.sketch.read_text(encoding="utf-8"))
    except ValueError as exc:
        parser.error(str(exc))  # Errors contain no source text or configuration values.
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / (args.output.name + ".ino")).write_text(updated, encoding="utf-8")
    directory = Path(__file__).resolve().parent
    for name in ("concap_cloud.h", "concap_transfer.h", "concap_setup.h", "README.md", "PROTOCOL.md"):
        shutil.copyfile(directory / name, args.output / name)
    print("Created a separate Concap sketch. Hardcoded network credentials were replaced with private board configuration.")
    print("Open the new .ino in Arduino IDE, follow README.md, and configure the board over USB.")


if __name__ == "__main__":
    main()
