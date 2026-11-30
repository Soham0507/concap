#pragma once
// Included AFTER the original sketch's definitions by install.py.
// Requires Espressif Arduino core >=3.3.12, ArduinoJson 7, OPI PSRAM.
#include <esp_arduino_version.h>
#if ESP_ARDUINO_VERSION < ESP_ARDUINO_VERSION_VAL(3, 3, 12)
#error "Update esp32 by Espressif Systems to 3.3.12 or newer (3.x)."
#endif
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <NetworkClientSecure.h>
#include <Preferences.h>
#include <mbedtls/sha256.h>
#include <mbedtls/version.h>
#include <time.h>
#include <esp_heap_caps.h>

// Keep the added media/JSON buffers out of the small internal Wi-Fi/TLS heap.
// OPI PSRAM is required; never silently fall back to exhausting internal RAM.
class ConcapJsonAllocator final : public ArduinoJson::Allocator {
 public:
  void *allocate(size_t size) override {
    return heap_caps_malloc(size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  }
  void deallocate(void *pointer) override { free(pointer); }
  void *reallocate(void *pointer, size_t size) override {
    return heap_caps_realloc(pointer, size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  }
};
static ConcapJsonAllocator ccJsonAllocator;

static Preferences ccPrefs;
static SemaphoreHandle_t ccStateMutex;
static StreamBufferHandle_t ccAudioBuffer;
static StaticStreamBuffer_t ccAudioStreamState;
static StreamBufferHandle_t ccUsbAudioBuffer;
static StaticStreamBuffer_t ccUsbAudioStreamState;
static uint8_t *ccUsbPendingFrame = nullptr;
static size_t ccUsbPendingFrameLength = 0;
static String ccOrigin, ccToken, ccPairOrigin, ccPairCode;
static String ccAckId, ccAckError;
static bool ccAckOk = false;
static volatile bool ccUploading = false, ccListen = false, ccUsbStreamRequested = false;
static volatile bool ccRefreshFiles = true;
static bool ccFilesTruncated = false;
static String ccFilesJson = "[]", ccSerialLine;
static const char *CC_FIRMWARE = "concap-esp32-1";
static bool ccSerialOverflow = false;
static uint32_t ccUsbLastFrameMs = 0;

static bool ccUsbSendPacket(uint8_t type, const uint8_t *payload, size_t length) {
  if (!Serial.dtr() || length > (type == 1 ? 512 * 1024 : type == 2 ? 8192 : 256)) return false;
  uint8_t header[9] = {'C', 'C', 'A', 'P', type,
    static_cast<uint8_t>(length), static_cast<uint8_t>(length >> 8),
    static_cast<uint8_t>(length >> 16), static_cast<uint8_t>(length >> 24)};
  if (Serial.write(header, sizeof(header)) != sizeof(header)) return false;
  size_t offset = 0;
  while (offset < length) {
    if (!Serial.dtr()) return false;
    size_t amount = length - offset;
    if (amount > 4096) amount = 4096;
    size_t written = Serial.write(payload + offset, amount);
    if (!written) return false;
    offset += written;
  }
  return true;
}

static void ccUsbStopStream() {
  ccUsbStreamRequested = false;
  if (ccUsbAudioBuffer) xStreamBufferReset(ccUsbAudioBuffer);
  uint8_t *pending = nullptr;
  if (ccStateMutex && xSemaphoreTake(ccStateMutex, portMAX_DELAY) == pdTRUE) {
    pending = ccUsbPendingFrame;
    ccUsbPendingFrame = nullptr;
    ccUsbPendingFrameLength = 0;
    xSemaphoreGive(ccStateMutex);
  }
  if (pending) free(pending);
}

static void ccUsbLiveLoop() {
  if (!Serial.dtr()) {
    if (ccUsbStreamRequested) ccUsbStopStream();
    return;
  }
  if (!ccUsbStreamRequested) return;

  if (ccUsbAudioBuffer && micOk) {
    uint8_t audio[2048];
    size_t length = xStreamBufferReceive(ccUsbAudioBuffer, audio, sizeof(audio), 0);
    length &= ~size_t(1);
    if (length && !ccUsbSendPacket(2, audio, length)) { ccUsbStopStream(); return; }
  }

  if (vidRec) {
    uint8_t *frame = nullptr;
    size_t frameLength = 0;
    if (ccStateMutex && xSemaphoreTake(ccStateMutex, 0) == pdTRUE) {
      frame = ccUsbPendingFrame; frameLength = ccUsbPendingFrameLength;
      ccUsbPendingFrame = nullptr; ccUsbPendingFrameLength = 0;
      xSemaphoreGive(ccStateMutex);
    }
    if (frame) {
      bool sent = ccUsbSendPacket(1, frame, frameLength);
      free(frame);
      if (!sent) ccUsbStopStream();
    }
    return;
  }
  if (!camOk || millis() - ccUsbLastFrameMs < 200) return;
  ccUsbLastFrameMs = millis();
  uint8_t *copy = nullptr;
  size_t length = 0;
  {
    ConcapControlGuard guard;
    camera_fb_t *frame = camOk && !camReinit ? grabValid() : nullptr;
    if (frame) {
      if (frame->len && frame->len <= 512 * 1024) {
        copy = static_cast<uint8_t *>(ps_malloc(frame->len));
        if (copy) { length = frame->len; memcpy(copy, frame->buf, length); }
      }
      esp_camera_fb_return(frame);
    }
  }
  if (copy) {
    bool sent = ccUsbSendPacket(1, copy, length);
    free(copy);
    if (!sent) ccUsbStopStream();
  }
}

void concapVideoFrame(const uint8_t *data, size_t length) {
  if (!ccUsbStreamRequested || !Serial.dtr() || !vidRec || !data ||
      !length || length > 512 * 1024 || millis() - ccUsbLastFrameMs < 200) return;
  uint8_t *copy = static_cast<uint8_t *>(ps_malloc(length));
  if (!copy) return;
  memcpy(copy, data, length);
  if (!ccStateMutex || xSemaphoreTake(ccStateMutex, 0) != pdTRUE) { free(copy); return; }
  uint8_t *old = ccUsbPendingFrame;
  ccUsbPendingFrame = copy; ccUsbPendingFrameLength = length;
  ccUsbLastFrameMs = millis();
  xSemaphoreGive(ccStateMutex);
  if (old) free(old);
}

static void ccCredentials(String &origin, String &token) {
  xSemaphoreTake(ccStateMutex, portMAX_DELAY);
  origin = ccOrigin; token = ccToken;
  xSemaphoreGive(ccStateMutex);
}

static void ccSaveCredentials(const String &origin, const String &token) {
  xSemaphoreTake(ccStateMutex, portMAX_DELAY);
  ccOrigin = origin; ccToken = token;
  ccPrefs.putString("origin", origin); ccPrefs.putString("token", token);
  xSemaphoreGive(ccStateMutex);
}

static String ccHex(const uint8_t *bytes, size_t length) {
  const char *alphabet = "0123456789abcdef";
  String value; value.reserve(length * 2);
  for (size_t i = 0; i < length; ++i) {
    value += alphabet[bytes[i] >> 4]; value += alphabet[bytes[i] & 15];
  }
  return value;
}

static void ccShaStart(mbedtls_sha256_context *ctx) {
  mbedtls_sha256_init(ctx);
#if MBEDTLS_VERSION_MAJOR >= 3
  mbedtls_sha256_starts(ctx, 0);
#else
  mbedtls_sha256_starts_ret(ctx, 0);
#endif
}
static void ccShaUpdate(mbedtls_sha256_context *ctx, const uint8_t *p, size_t n) {
#if MBEDTLS_VERSION_MAJOR >= 3
  mbedtls_sha256_update(ctx, p, n);
#else
  mbedtls_sha256_update_ret(ctx, p, n);
#endif
}
static String ccShaFinish(mbedtls_sha256_context *ctx) {
  uint8_t bytes[32];
#if MBEDTLS_VERSION_MAJOR >= 3
  mbedtls_sha256_finish(ctx, bytes);
#else
  mbedtls_sha256_finish_ret(ctx, bytes);
#endif
  mbedtls_sha256_free(ctx);
  return ccHex(bytes, sizeof bytes);
}

static int ccRequest(const char *method, const String &path, const uint8_t *data,
                     size_t length, const char *mime, JsonDocument *result = nullptr,
                     const String &enrollOrigin = "") {
  String origin, token; ccCredentials(origin, token);
  if (enrollOrigin.length()) origin = enrollOrigin;
  if (!origin.startsWith("https://") || (!enrollOrigin.length() && !token.length())) return -1;
  NetworkClientSecure tls;
  tls.useBuiltinCACertBundle();  // Certificate AND hostname verification, never setInsecure().
  HTTPClient http;
  http.setConnectTimeout(8000); http.setTimeout(12000);
  http.setFollowRedirects(HTTPC_DISABLE_FOLLOW_REDIRECTS);
  if (!http.begin(tls, origin + "/api/esp32-agent" + path)) return -1;
  http.addHeader("Content-Type", mime);
  if (!enrollOrigin.length()) http.addHeader("Authorization", "Bearer " + token);
  int code = http.sendRequest(method, const_cast<uint8_t *>(data), length);
  if (code >= 200 && code < 300 && result) {
    int size = http.getSize();
    if (size < 0 || size > 32768 || deserializeJson(*result, http.getString())) code = -2;
  }
  http.end();
  if (code == 401 && !enrollOrigin.length()) {
    ccSaveCredentials(origin, "");
    Serial.println("Concap access revoked. Pair this board again.");
  }
  return code;
}

static int ccJson(const String &path, JsonDocument &body, JsonDocument *result = nullptr,
                  const String &enrollOrigin = "") {
  String encoded; serializeJson(body, encoded);
  return ccRequest("POST", path, reinterpret_cast<const uint8_t *>(encoded.c_str()),
                   encoded.length(), "application/json", result, enrollOrigin);
}

static String ccBaseName(const String &name) {
  int slash = name.lastIndexOf('/');
  return slash >= 0 ? name.substring(slash + 1) : name;
}
static bool ccSafeName(const String &name) {
  if (!name.length() || name.length() > 96 || name.indexOf("..") >= 0) return false;
  for (size_t i = 0; i < name.length(); ++i) {
    char c = name[i];
    if (!isalnum(static_cast<unsigned char>(c)) && c != '_' && c != '-' && c != '.') return false;
  }
  return isalnum(static_cast<unsigned char>(name[0]));
}

static void ccReadFiles() {
  JsonDocument files(&ccJsonAllocator); JsonArray list = files.to<JsonArray>();
  ccFilesTruncated = false;
  if (sdOk) {
    File directory = sdfs->open("/rec");
    if (directory) {
      for (File f = directory.openNextFile(); f; f = directory.openNextFile()) {
        String name = ccBaseName(String(f.name()));
        if (!f.isDirectory() && ccSafeName(name)) {
          if (list.size() >= 100) { ccFilesTruncated = true; f.close(); break; }
          JsonObject item = list.add<JsonObject>();
          item["name"] = name; item["size"] = f.size();
        }
        f.close();
      }
      directory.close();
    }
  }
  ccFilesJson = ""; serializeJson(files, ccFilesJson);
  ccRefreshFiles = false;
}

#include "concap_transfer.h"
#include "concap_setup.h"

static bool ccExecute(const String &action, JsonObject payload, String &error) {
  bool ok = false;
  String snapshotName;
  {
    ConcapControlGuard guard;
    if (action == "start_audio") ok = audRec || startAudio(++fileCounter);
    else if (action == "stop_audio") { stopAudio(); ok = true; }
    else if (action == "start_video") ok = vidRec || startVideo(++fileCounter);
    else if (action == "stop_video") { stopVideo(); ok = true; }
    else if (action == "start_both") {
      uint32_t number = ++fileCounter;
      bool a = audRec || startAudio(number), v = vidRec || startVideo(number);
      ok = a && v;
    } else if (action == "stop_both") { stopAudio(); stopVideo(); ok = true; }
    else if (action == "refresh_files") { ccRefreshFiles = true; ok = true; }
    else if (action == "camera_settings") {
      sensor_t *sensor = esp_camera_sensor_get();
      JsonObject settings = payload["settings"].as<JsonObject>();
      ok = sensor && !vidRec;
      if (ok) {
        if (!settings["frame"].isNull()) {
          String frame = settings["frame"].as<String>();
          if (frame != "QVGA" && frame != "VGA" && frame != "SVGA") ok = false;
          else {
            static char frameName[8]; frame.toCharArray(frameName, sizeof frameName);
            ok &= sensor->set_framesize(sensor, frameFromName(frameName)) == 0;
            curFrame = frameName;
          }
        }
        if (!settings["quality"].isNull()) {
          int quality = settings["quality"];
          if (quality < 4 || quality > 63) ok = false;
          else { curQuality = quality; ok &= sensor->set_quality(sensor, quality) == 0; }
        }
        if (!settings["mirror"].isNull()) { curMirror = settings["mirror"].as<bool>(); ok &= sensor->set_hmirror(sensor, curMirror) == 0; }
        if (!settings["vflip"].isNull()) { curVflip = settings["vflip"].as<bool>(); ok &= sensor->set_vflip(sensor, curVflip) == 0; }
      } else error = "device_busy";
    } else if (action == "snapshot" && sdOk && camOk && !ccUploading) {
      camera_fb_t *frame = grabValid();
      if (frame) {
        String path = recPath("img", ++fileCounter, "jpg");
        File file = sdfs->open(path, FILE_WRITE);
        ok = file && file.write(frame->buf, frame->len) == frame->len;
        if (file) file.close();
        esp_camera_fb_return(frame);
        if (ok) snapshotName = ccBaseName(path);
      }
    } else if (action == "upload_file") {
      // Start outside the control guard; transfers never hold the stop-recording lock.
      snapshotName = payload["filename"].as<String>();
      ok = ccSafeName(snapshotName) && !ccUploading;
      if (!ok) error = "device_busy";
    }
  }
  if (ok && snapshotName.length()) ok = ccStartUpload(snapshotName);
  ccRefreshFiles = true;
  if (!ok && !error.length()) error = "command_failed";
  return ok;
}

static void ccPair() {
  String origin, code;
  xSemaphoreTake(ccStateMutex, portMAX_DELAY);
  origin = ccPairOrigin; code = ccPairCode; ccPairCode = ""; ccPairOrigin = "";
  xSemaphoreGive(ccStateMutex);
  if (!code.length()) return;
  JsonDocument request(&ccJsonAllocator), response(&ccJsonAllocator);
  request["pairing_code"] = code; request["firmware"] = CC_FIRMWARE;
  uint64_t hardware = ESP.getEfuseMac();
  mbedtls_sha256_context hash; ccShaStart(&hash);
  ccShaUpdate(&hash, reinterpret_cast<uint8_t *>(&hardware), sizeof hardware);
  request["hardware_id"] = ccShaFinish(&hash);
  int status = ccJson("/enroll", request, &response, origin);
  code = ""; request.clear();
  if (status >= 200 && status < 300 && response["token"].is<String>()) {
    ccSaveCredentials(origin, response["token"].as<String>());
    Serial.println("Concap paired. Use your website for everyday controls.");
  } else Serial.println("Concap pairing failed. Check Wi-Fi, HTTPS address and a fresh pairing code.");
  response.clear();
}

static void ccCloudTask(void *) {
  uint32_t lastFiles = 0, lastFrame = 0, retryDelay = 1000;
  uint8_t *audio = static_cast<uint8_t *>(ps_malloc(64000));
  for (;;) {
    if (WiFi.status() != WL_CONNECTED || time(nullptr) < 1700000000) {
      ccListen = false; vTaskDelay(pdMS_TO_TICKS(1000)); continue;
    }
    ccPair();
    String origin, token; ccCredentials(origin, token);
    if (!token.length()) { ccListen = false; vTaskDelay(pdMS_TO_TICKS(1000)); continue; }
    if (ccRefreshFiles || ((!audRec && !vidRec) && millis() - lastFiles > 10000)) {
      ccReadFiles(); lastFiles = millis();
    }
    JsonDocument request(&ccJsonAllocator), response(&ccJsonAllocator), files(&ccJsonAllocator);
    JsonObject status = request["status"].to<JsonObject>();
    status["camera"] = camOk; status["microphone"] = micOk; status["sd"] = sdOk;
    status["recording_audio"] = audRec; status["recording_video"] = vidRec;
    status["audio_ms"] = audRec ? millis() - audStartMs : 0;
    status["video_ms"] = vidRec ? millis() - vidStartMs : 0;
    status["sd_total"] = sdOk ? sdTotal() : 0; status["sd_used"] = sdOk ? sdUsed() : 0;
    status["uploading"] = ccUploading; status["firmware"] = CC_FIRMWARE;
    deserializeJson(files, ccFilesJson); status["files"] = files.as<JsonArray>();
    status["files_truncated"] = ccFilesTruncated;
    if (ccAckId.length()) {
      request["ack"]["id"] = ccAckId; request["ack"]["ok"] = ccAckOk;
      if (!ccAckOk) request["ack"]["error_code"] = ccAckError;
    }
    int code = ccJson("/poll", request, &response);
    if (code < 200 || code >= 300) {
      ccListen = false;
      vTaskDelay(pdMS_TO_TICKS(retryDelay)); retryDelay = retryDelay >= 15000 ? 30000 : retryDelay * 2; continue;
    }
    retryDelay = 1000;
    JsonObject command = response["command"].as<JsonObject>();
    if (!command.isNull()) {
      String id = command["id"].as<String>();
      ccAckId = id;
      if (id == ccPrefs.getString("lastid", "")) {
        int last = ccPrefs.getInt("lastok", -1);
        ccAckOk = last == 1;
        ccAckError = last == -1 ? "execution_unknown" : ccPrefs.getString("lasterr", "command_failed");
      } else if (command["expires_unix"].as<int64_t>() <= static_cast<int64_t>(time(nullptr))) {
        ccAckOk = false; ccAckError = "command_expired";
      } else {
        // Persist BEFORE acting: an interrupted execution must never restart recording on replay.
        ccPrefs.putString("lastid", id); ccPrefs.putInt("lastok", -1);
        ccAckError = "";
        ccAckOk = ccExecute(command["action"].as<String>(), command["payload"].as<JsonObject>(), ccAckError);
        ccPrefs.putInt("lastok", ccAckOk ? 1 : 0); ccPrefs.putString("lasterr", ccAckError);
      }
    }
    bool listen = response["view"]["audio"].as<bool>();
    if (!listen || !ccListen) if (ccAudioBuffer) xStreamBufferReset(ccAudioBuffer);
    ccListen = listen && audio && ccAudioBuffer;
    if (ccListen) {
      size_t length = xStreamBufferReceive(ccAudioBuffer, audio, 64000, 0); length &= ~size_t(1);
      if (length) ccRequest("POST", "/audio", audio, length, "application/octet-stream");
    }
    if (response["view"]["camera"].as<bool>() && camOk && !camReinit && millis() - lastFrame > 1000) {
      // Never hold a camera-owned frame during a slow network request, and
      // serialize capture with the local reinitialization/settings controls.
      uint8_t *preview = nullptr;
      size_t length = 0;
      {
        ConcapControlGuard guard;
        camera_fb_t *frame = camOk && !camReinit ? grabValid() : nullptr;
        if (frame) {
          if (frame->len <= 512 * 1024) {
            preview = static_cast<uint8_t *>(ps_malloc(frame->len));
            if (preview) { length = frame->len; memcpy(preview, frame->buf, length); }
          }
          esp_camera_fb_return(frame);
        }
      }
      if (preview) {
        ccRequest("POST", "/frame", preview, length, "image/jpeg");
        free(preview);
      }
      lastFrame = millis();
    }
    vTaskDelay(pdMS_TO_TICKS(500));
  }
}

String concapWifiSsid() { return ccPrefs.getString("ssid", ""); }
String concapWifiPassword() { return ccPrefs.getString("wifi", ""); }
String concapHotspotPassword() { return ccPrefs.getString("hotspot", ""); }

void concapPrepare() {
  ccPrefs.begin("concap", false);
  ccStateMutex = xSemaphoreCreateMutex();
  (void)concapControlMutex();
  uint8_t *storage = static_cast<uint8_t *>(ps_malloc(64001));
  ccAudioBuffer = storage ? xStreamBufferCreateStatic(64001, 1, storage, &ccAudioStreamState) : nullptr;
  uint8_t *usbStorage = static_cast<uint8_t *>(ps_malloc(32769));
  ccUsbAudioBuffer = usbStorage ? xStreamBufferCreateStatic(32769, 1, usbStorage, &ccUsbAudioStreamState) : nullptr;
  ccOrigin = ccPrefs.getString("origin", ""); ccToken = ccPrefs.getString("token", "");
  if (ccPrefs.getString("hotspot", "").length() < 8) {
    uint8_t random[16]; esp_fill_random(random, sizeof random);
    ccPrefs.putString("hotspot", ccHex(random, sizeof random));
  }
  ccSetupApplyPending();
}
void concapBegin() {
  // Independent of PSRAM/cloud controls below: lets a device still be
  // configured over the web form even when cloud recording can't run.
  ccSetupBegin();
  if (!psramFound() || !ccAudioBuffer || !ccStateMutex) {
    Serial.println("Concap cloud controls need working OPI PSRAM. Local recorder controls remain available.");
    return;
  }
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  WiFi.setAutoReconnect(true);
  if (xTaskCreatePinnedToCore(ccCloudTask, "concap", 16384, nullptr, 1, nullptr, 1) != pdPASS) {
    Serial.println("Concap cloud task could not start. Local recorder controls remain available.");
    return;
  }
  Serial.println("Concap ready for private USB configuration. See the downloaded README.");
}
void concapAudioSamples(const uint8_t *samples, size_t length) {
  if (ccListen && ccAudioBuffer) xStreamBufferSend(ccAudioBuffer, samples, length, 0);
  if (ccUsbStreamRequested && ccUsbAudioBuffer) xStreamBufferSend(ccUsbAudioBuffer, samples, length, 0);
}
void concapLoop() {
  while (Serial.available()) {
    char c = static_cast<char>(Serial.read());
    if (c == '\r') continue;
    if (c != '\n') {
      if (ccSerialLine.length() < 768 && !ccSerialOverflow) ccSerialLine += c;
      else { ccSerialOverflow = true; ccSerialLine = ""; }
      continue;
    }
    JsonDocument input(&ccJsonAllocator);
    bool valid = !ccSerialOverflow && !deserializeJson(input, ccSerialLine);
    ccSerialLine = ""; ccSerialOverflow = false;
    if (!valid) { Serial.println("Invalid setup JSON. No values were echoed."); continue; }
    if (input["concap_usb_stream"].is<String>()) {
      String command = input["concap_usb_stream"].as<String>();
      if (command == "start" && Serial.dtr()) {
        ccUsbStopStream();
        ccUsbStreamRequested = true;
        ccUsbLastFrameMs = 0;
        char status[112];
        int length = snprintf(status, sizeof(status),
          "{\"camera\":%s,\"microphone\":%s}",
          camOk ? "true" : "false", (micOk && ccUsbAudioBuffer) ? "true" : "false");
        if (length > 0 && length < static_cast<int>(sizeof(status)))
          ccUsbSendPacket(3, reinterpret_cast<const uint8_t *>(status), static_cast<size_t>(length));
      } else if (command == "stop") ccUsbStopStream();
      else Serial.println("Invalid USB live-view command.");
    } else if (input["wifi_ssid"].is<String>() && input["wifi_password"].is<String>()) {
      String ssid = input["wifi_ssid"], password = input["wifi_password"];
      if (ssid.length() && ssid.length() <= 32 && password.length() <= 63) {
        ccPrefs.putString("ssid", ssid); ccPrefs.putString("wifi", password);
        input.clear(); password = ""; Serial.println("Wi-Fi configured. Restarting."); delay(100); ESP.restart();
      }
    } else if (input["hotspot_password"].is<String>()) {
      String password = input["hotspot_password"];
      if (password.length() >= 8 && password.length() <= 63) {
        ccPrefs.putString("hotspot", password); input.clear(); password = "";
        Serial.println("Hotspot configured. Restart the board to use it.");
      }
    } else if (input["concap_url"].is<String>() && input["pairing_code"].is<String>()) {
      String origin = input["concap_url"], code = input["pairing_code"];
      while (origin.endsWith("/")) origin.remove(origin.length() - 1);
      bool safe = origin.startsWith("https://") && origin.length() <= 240
                  && origin.indexOf('/', 8) < 0 && origin.indexOf('?') < 0
                  && origin.indexOf('#') < 0 && origin.indexOf('@') < 0 && code.length() == 32;
      if (safe) {
        xSemaphoreTake(ccStateMutex, portMAX_DELAY);
        ccPairOrigin = origin; ccPairCode = code;
        xSemaphoreGive(ccStateMutex);
        Serial.println("Pairing queued. Waiting for Wi-Fi and verified time.");
      } else Serial.println("Use an HTTPS site origin and a fresh one-time pairing code.");
    } else Serial.println("Unknown setup command. No values were echoed.");
    input.clear();
  }
  ccSetupLoop();
  ccUsbLiveLoop();
}
