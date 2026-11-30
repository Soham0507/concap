#pragma once
// Phone-friendly Wi-Fi + pairing setup, as a simpler alternative to typing
// JSON into the USB Serial Monitor. Requires app/routers/esp32.py's
// `concap_cloud.h` already included (ccPrefs, ccJsonAllocator, ccPairOrigin,
// ccPairCode, ccStateMutex). Runs its own tiny HTTP server on port 8080 so it
// never competes with the original recorder sketch's own local web UI
// (typically on port 80, reached through the board's existing AP_SSID/
// AP_PASS fallback hotspot). Does not create or manage the Wi-Fi hotspot
// itself; it only serves a form over whatever network the board already has
// a local interface on (its own fallback AP, or an existing Wi-Fi connection
// for re-setup).
#include <WebServer.h>

static WebServer ccSetupServer(8080);
static bool ccSetupServerStarted = false;

static const char CC_SETUP_PAGE[] PROGMEM = R"HTML(<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Concap device setup</title>
<style>
body{font-family:system-ui,sans-serif;max-width:480px;margin:24px auto;padding:0 16px;color:#222}
h1{font-size:20px}label{display:block;margin-top:16px;font-weight:600}
input,textarea{width:100%;box-sizing:border-box;padding:10px;font-size:16px;margin-top:4px;border:1px solid #ccc;border-radius:6px;font-family:inherit}
textarea{height:90px;font-family:monospace;font-size:13px}
button{margin-top:20px;width:100%;padding:12px;font-size:16px;background:#ea580c;color:#fff;border:0;border-radius:6px}
p.hint{color:#666;font-size:13px}
</style></head><body>
<h1>Set up this Concap device</h1>
<p class="hint">Enter your Wi-Fi details below. If you also have a setup code from Concap's ESP32-CAM page, paste it in too and the device will pair itself. Tap Save &mdash; the board restarts and connects on its own.</p>
<form method="POST" action="/setup">
<label>Wi-Fi network name (SSID)<input name="ssid" maxlength="32" required></label>
<label>Wi-Fi password<input name="password" type="password" maxlength="63"></label>
<label>Setup code from Concap (optional)
<textarea name="setup" placeholder='{"concap_url":"https://...","pairing_code":"..."}'></textarea></label>
<button type="submit">Save and restart</button>
</form>
</body></html>
)HTML";

static const char CC_SETUP_DONE_PAGE[] PROGMEM =
  "<!doctype html><body style='font-family:system-ui,sans-serif;max-width:480px;"
  "margin:40px auto;padding:0 16px'><h1>Saved</h1><p>The device is restarting and "
  "will connect to your Wi-Fi. You can close this page.</p></body></html>";

static bool ccSetupSsidOk(const String &ssid) { return ssid.length() > 0 && ssid.length() <= 32; }
static bool ccSetupPasswordOk(const String &password) { return password.length() <= 63; }

// Mirrors the validation applied to the same two fields from the Serial
// Monitor JSON path in concapLoop(), kept independent on purpose: the two
// entry points must never need to stay in lockstep for a change in one to be
// safe, and duplicating ~5 short checks is cheap next to that coupling.
static bool ccSetupParsePairing(const String &text, String &origin, String &code) {
  if (!text.length()) return true;  // pairing is optional on this form
  JsonDocument input(&ccJsonAllocator);
  if (deserializeJson(input, text)) return false;
  if (!input["concap_url"].is<String>() || !input["pairing_code"].is<String>()) return false;
  origin = input["concap_url"].as<String>();
  code = input["pairing_code"].as<String>();
  while (origin.endsWith("/")) origin.remove(origin.length() - 1);
  bool safe = origin.startsWith("https://") && origin.length() <= 240
              && origin.indexOf('/', 8) < 0 && origin.indexOf('?') < 0
              && origin.indexOf('#') < 0 && origin.indexOf('@') < 0 && code.length() == 32;
  input.clear();
  return safe;
}

static void ccSetupHandleRoot() {
  ccSetupServer.send_P(200, "text/html", CC_SETUP_PAGE);
}

static void ccSetupHandleSave() {
  String ssid = ccSetupServer.arg("ssid");
  String password = ccSetupServer.arg("password");
  String setup = ccSetupServer.arg("setup");
  setup.trim();
  if (!ccSetupSsidOk(ssid) || !ccSetupPasswordOk(password)) {
    ccSetupServer.send(400, "text/plain",
      "Enter a Wi-Fi network name (up to 32 characters) and a password up to 63 characters.");
    return;
  }
  String origin, code;
  if (!ccSetupParsePairing(setup, origin, code)) {
    ccSetupServer.send(400, "text/plain",
      "That setup code was not recognized. Copy it again from Concap's ESP32-CAM page, or leave it blank.");
    return;
  }
  ccPrefs.putString("ssid", ssid);
  ccPrefs.putString("wifi", password);
  if (origin.length()) { ccPrefs.putString("pend_o", origin); ccPrefs.putString("pend_c", code); }
  password = ""; code = "";
  ccSetupServer.send_P(200, "text/html", CC_SETUP_DONE_PAGE);
  delay(300);
  ESP.restart();
}

static void ccSetupBegin() {
  ccSetupServer.on("/", HTTP_GET, ccSetupHandleRoot);
  ccSetupServer.on("/setup", HTTP_POST, ccSetupHandleSave);
  ccSetupServer.onNotFound(ccSetupHandleRoot);
  ccSetupServer.begin();
  ccSetupServerStarted = true;
}

static void ccSetupLoop() {
  if (ccSetupServerStarted) ccSetupServer.handleClient();
}

// Applies a pairing intent saved by ccSetupHandleSave before the restart
// that brings up the newly configured Wi-Fi. Call once, from
// concapPrepare(), before anything else reads ccPairOrigin/ccPairCode.
static void ccSetupApplyPending() {
  String origin = ccPrefs.getString("pend_o", ""), code = ccPrefs.getString("pend_c", "");
  if (origin.length() && code.length()) {
    ccPairOrigin = origin; ccPairCode = code;
    ccPrefs.remove("pend_o"); ccPrefs.remove("pend_c");
  }
}
