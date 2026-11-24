#pragma once
// Private, checksum-verified direct-to-storage transfers. Never delete SD files.
static String ccTransferName;

static void ccUploadTask(void *) {
  String name = ccTransferName;
  bool ok = false;
  File file;
  do {
    if (!sdOk || !ccSafeName(name)) break;
    if ((audRec && ccBaseName(audName) == name) || (vidRec && ccBaseName(vidName) == name)) break;
    file = sdfs->open("/rec/" + name, FILE_READ);
    if (!file || file.isDirectory() || !file.size()) break;
    size_t size = file.size();
    String kind = name.endsWith(".wav") ? "audio" : name.endsWith(".avi") ? "video" : name.endsWith(".jpg") ? "snapshot" : "";
    if (!kind.length()) break;
    mbedtls_sha256_context hash; ccShaStart(&hash);
    uint8_t block[4096];
    while (file.available()) {
      size_t n = file.read(block, sizeof block);
      if (!n) break;
      ccShaUpdate(&hash, block, n);
      vTaskDelay(1);
    }
    String checksum = ccShaFinish(&hash);
    if (file.position() != size || file.size() != size || !file.seek(0)) break;
    JsonDocument request(&ccJsonAllocator), response(&ccJsonAllocator);
    request["name"] = name; request["kind"] = kind; request["size"] = size; request["sha256"] = checksum;
    int code = ccJson("/uploads/init", request, &response);
    if (code < 200 || code >= 300) break;
    if (response["complete"].as<bool>()) { ok = true; break; }
    String id = response["media_id"].as<String>();
    if (!id.length()) break;
    if (!response["already_uploaded"].as<bool>()) {
      String url = response["upload_url"].as<String>();
      if (!url.startsWith("https://storage.googleapis.com/upload/")) break;
      NetworkClientSecure tls; tls.useBuiltinCACertBundle();
      HTTPClient http;
      http.setConnectTimeout(10000); http.setTimeout(60000);
      http.setFollowRedirects(HTTPC_DISABLE_FOLLOW_REDIRECTS);
      if (!http.begin(tls, url)) break;
      // No Concap authorization header is ever sent to the storage provider.
      const char *mime = kind == "audio" ? "audio/wav" : kind == "snapshot" ? "image/jpeg" : "video/x-msvideo";
      http.addHeader("Content-Type", mime);
      code = http.sendRequest("PUT", &file, size);
      http.end(); url = "";
      if (code != 200 && code != 201) break;
    }
    file.close();
    JsonDocument finish(&ccJsonAllocator), result(&ccJsonAllocator);
    // Server verification may take several minutes for long files. Retry its
    // idempotent completion; a lost response never starts a second analysis.
    for (int attempt = 0; attempt < 12; ++attempt) {
      code = ccJson("/uploads/" + id + "/complete", finish, &result);
      if (code >= 200 && code < 300 && result["complete"].as<bool>()) { ok = true; break; }
      if (code == 401 || code == 403 || code == 404) break;
      vTaskDelay(pdMS_TO_TICKS(5000));
    }
  } while (false);
  if (file) file.close();
  ccUploading = false; ccRefreshFiles = true;
  Serial.println(ok ? "Concap transfer verified; SD original retained." : "Concap transfer incomplete; SD original retained. Retry from the website.");
  vTaskDelete(nullptr);
}

static bool ccStartUpload(const String &name) {
  if (ccUploading || !ccSafeName(name)) return false;
  ccTransferName = name; ccUploading = true;
  if (xTaskCreatePinnedToCore(ccUploadTask, "cc-upload", 12288, nullptr, 1, nullptr, 1) != pdPASS) {
    ccUploading = false; return false;
  }
  return true;
}
