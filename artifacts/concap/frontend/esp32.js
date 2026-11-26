/* ESP32-CAM device workspace. Uses the authenticated fetch patch from auth.js.
 * All device/file/status strings are rendered with textContent. Pairing codes
 * live only in memory. Live preview/audio leases stop on hide/selection/sign-out. */
(function () {
  "use strict";
  var API = "/api/esp32";
  var $ = function (id) { return document.getElementById(id); };
  var S = {
    devices: [], canPair: false, sel: null, device: null, commands: [],
    statusTimer: null, mediaTimer: null, mediaOffset: 0, mediaTotal: 0, media: [],
    viewing: false, listening: false, leaseTimer: null, frameTimer: null, frameUrl: null,
    audioCtx: null, audioTimer: null, audioAfter: null, audioNext: 0, gen: 0,
    codeTimer: null, codeExpires: null, authGen: 0, audioPrimed: false, commandNotice: null,
    usbLink: null, usbAudioCtx: null, usbAudioNext: 0, usbFrameUrl: null, usbGen: 0,
    usbClosing: false, usbHello: false, usbHelloTimer: null
  };
  var MAX_AUDIO_AHEAD = 2.0; // seconds — bounded playback queue
  var ACTION_LABEL = {
    start_audio: "Start audio", stop_audio: "Stop audio", start_video: "Start video",
    stop_video: "Stop video", start_both: "Start both", stop_both: "Stop both",
    snapshot: "Snapshot", refresh_files: "Refresh SD list", upload_file: "Upload file",
    camera_settings: "Camera settings"
  };

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }
  function btn(text, cls, onClick) {
    var b = el("button", cls, text); b.type = "button";
    b.addEventListener("click", onClick); return b;
  }
  async function api(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
    var r = await fetch(API + path, init);
    if (!r.ok) {
      var msg = "Request failed (" + r.status + ").";
      try { var j = await r.json(); if (j && typeof j.detail === "string") msg = j.detail; } catch (e) {}
      var err = new Error(msg); err.status = r.status; throw err;
    }
    if (opts.raw) return r;
    if (r.status === 204) return null;
    return r.json();
  }
  function alertMsg(text, ok) {
    var a = $("esp-alert");
    if (!text) { a.hidden = true; a.textContent = ""; return; }
    a.textContent = text; a.className = "esp-alert" + (ok ? " ok" : "");
    a.setAttribute("role", ok ? "status" : "alert"); a.hidden = false;
  }
  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1073741824).toFixed(2) + " GB";
  }
  function fmtMs(ms) {
    var s = Math.floor((Number(ms) || 0) / 1000), m = Math.floor(s / 60);
    return String(m).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
  }
  function fmtWhen(iso) {
    if (!iso) return "never";
    var d = new Date(iso); if (isNaN(d)) return "unknown";
    var diff = (Date.now() - d.getTime()) / 1000;
    if (diff < 60 && diff > -5) return "just now";
    if (diff < 3600 && diff > 0) return Math.round(diff / 60) + " min ago";
    return d.toLocaleString();
  }
  function online(d) { return !!(d && d.connected && d.paired && !d.revoked); }
  function controlsOk() { return S.canPair && online(S.device); }
  function saveBlob(blob, name) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a"); a.href = url; a.download = name || "download";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1500);
  }
  function filenameFrom(resp, fallback) {
    var cd = resp.headers.get("Content-Disposition") || "";
    var m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(cd);
    return m ? decodeURIComponent(m[1]) : fallback;
  }

  /* ---------- device list ---------- */
  async function loadDevices() {
    $("esp-list-status").textContent = "Loading devices…";
    try {
      var auth = S.authGen;
      var data = await api("/devices");
      if (auth !== S.authGen) return;
      S.devices = Array.isArray(data.items) ? data.items : [];
      S.canPair = !!data.can_pair;
      $("esp-preview").hidden = S.canPair;
      $("esp-usb-consent").hidden = !S.canPair;
      $("esp-usb-connect").hidden = !S.canPair;
      $("esp-usb-connect").disabled = !S.canPair || !$("esp-usb-permission").checked;
      if (!S.canPair) $("esp-usb-msg").textContent = "Sign in with your own Concap account to use a connected device.";
      $("esp-pair-form").hidden = !S.canPair;
      if (!S.canPair) { S.devices = []; }
      $("esp-list-status").textContent = S.devices.length ? "" : (S.canPair ? "No boards paired yet." : "Devices are available after you sign in with your own account.");
      renderList();
      if (S.sel && !S.devices.some(function (d) { return d.id === S.sel; })) select(null);
    } catch (e) {
      $("esp-list-status").textContent = "";
      alertMsg("Could not load devices: " + e.message);
      var retry = btn("Retry", "secondary esp-small", function () { alertMsg(""); loadDevices(); });
      $("esp-list").replaceChildren(el("li")); $("esp-list").firstChild.appendChild(retry);
    }
  }
  function renderList() {
    var ul = $("esp-list"); ul.replaceChildren();
    S.devices.forEach(function (d) {
      var li = el("li");
      var b = el("button", "esp-dev"); b.type = "button";
      var st = d.status || {};
      var rec = online(d) && (st.recording_audio || st.recording_video);
      b.appendChild(el("span", "esp-led" + (rec ? " rec" : online(d) ? " on" : "")));
      b.appendChild(el("span", "nm", d.name));
      b.appendChild(el("span", "sub", d.revoked ? "Disconnected" : !d.paired ? "Waiting for pairing" : online(d) ? (rec ? "Online · recording (confirmed)" : "Online") : "Offline · seen " + fmtWhen(d.last_seen_at)));
      b.setAttribute("aria-current", d.id === S.sel ? "true" : "false");
      b.addEventListener("click", function () { select(d.id); });
      li.appendChild(b); ul.appendChild(li);
    });
  }

  /* ---------- selection & status ---------- */
  function select(id) {
    stopLive();
    clearTimeout(S.statusTimer); clearTimeout(S.mediaTimer);
    S.gen++;
    S.sel = id; S.device = null; S.commands = []; S.mediaOffset = 0; S.commandNotice = null;
    renderDevice(); alertMsg("");
    renderList();
    $("esp-console").hidden = !id; $("esp-empty").hidden = !!id;
    if (!id) return;
    $("esp-dev-name").textContent = "Loading…";
    refreshDevice(true);
    loadMedia();
  }
  async function refreshDevice(first) {
    var id = S.sel, gen = S.gen;
    clearTimeout(S.statusTimer);
    if (!id || document.hidden) return;
    try {
      var data = await api("/devices/" + encodeURIComponent(id));
      if (gen !== S.gen) return;
      S.device = data.device; S.commands = Array.isArray(data.commands) ? data.commands : [];
      var i = S.devices.findIndex(function (d) { return d.id === id; });
      if (i >= 0) { S.devices[i] = S.device; renderList(); }
      renderDevice();
      if (first) alertMsg("");
    } catch (e) {
      if (gen !== S.gen) return;
      if (e.status === 404) { alertMsg("That device is no longer available."); select(null); loadDevices(); return; }
      alertMsg("Could not refresh device status: " + e.message + " Retrying.");
    }
    if (gen === S.gen) S.statusTimer = setTimeout(refreshDevice, 3000);
  }
  function renderDevice() {
    var d = S.device, ok = controlsOk();
    document.querySelectorAll("#esp-console [data-action]").forEach(function (b) { b.disabled = !ok; });
    $("esp-settings-submit").disabled = !ok;
    $("esp-view").disabled = !ok && !S.viewing;
    $("esp-listen").disabled = !ok && !S.listening;
    $("esp-repair").disabled = !S.canPair || !d;
    $("esp-remove").disabled = !S.canPair || !d;
    if (!d) return;
    var st = d.status || {}, on = online(d);
    $("esp-dev-name").textContent = d.name;
    var pill = $("esp-dev-pill");
    pill.textContent = d.revoked ? "Disconnected" : !d.paired ? "Not paired yet" : on ? "Online" : "Offline";
    pill.className = "esp-pill " + (on ? "on" : "off");
    $("esp-dev-meta").textContent = "Last seen " + fmtWhen(d.last_seen_at) + " · last synced " + fmtWhen(d.last_synced_at) + (st.firmware ? " · firmware " + st.firmware : "");
    var h = $("esp-health"); h.replaceChildren();
    [["Camera", st.camera ? "Ready" : "Not reported"], ["Microphone", st.microphone ? "Ready" : "Not reported"],
     ["SD card", st.sd ? fmtBytes(st.sd_used) + " / " + fmtBytes(st.sd_total) : "Not reported"],
     ["Upload", st.uploading ? "In progress" : "Idle"]].forEach(function (p) {
      var w = el("div"); w.appendChild(el("dt", null, p[0])); w.appendChild(el("dd", null, p[1])); h.appendChild(w);
    });
    var rs = $("esp-rec-state"), parts = [];
    if (on && st.recording_audio) parts.push("Audio " + fmtMs(st.audio_ms));
    if (on && st.recording_video) parts.push("Video " + fmtMs(st.video_ms));
    rs.textContent = parts.length ? "Recording (confirmed by board): " + parts.join(" · ") : on ? "Not recording" : "Unknown while offline";
    rs.className = "esp-rec-state" + (parts.length ? " live" : "");
    $("esp-offline-note").hidden = on;
    if (!on && (S.viewing || S.listening)) { stopLive(); $("esp-live-msg").textContent = "Live view stopped because the board went offline."; }
    renderCommands(); renderFiles(st);
  }
  function renderCommands() {
    var ol = $("esp-cmds"); ol.replaceChildren();
    if (!S.commands.length) { ol.appendChild(el("li", null, "No recent commands.")); return; }
    S.commands.slice(0, 15).forEach(function (c) {
      var li = el("li");
      li.appendChild(el("span", null, (ACTION_LABEL[c.action] || c.action) + " · " + fmtWhen(c.created_at)));
      var label = { queued: "Queued", sent: "Sent to board", succeeded: "Board confirmed", failed: "Failed", expired: "Acknowledgement timed out" }[c.state] || c.state;
      li.appendChild(el("span", "st st-" + c.state, label + (c.error_code ? " (" + c.error_code + ")" : "")));
      ol.appendChild(li);
    });
    var notice = S.commands.find(function (c) { return c.id === S.commandNotice; });
    if (notice && ["succeeded", "failed", "expired"].indexOf(notice.state) >= 0) {
      S.commandNotice = null;
      var action = ACTION_LABEL[notice.action] || notice.action;
      alertMsg(notice.state === "succeeded" ? action + " confirmed by board." :
        notice.state === "expired" ? action + " was not acknowledged before the deadline. Check the board's current recording state; use Stop if needed." :
        action + " failed. Check the board's status before retrying.", notice.state === "succeeded");
    }
  }
  function renderFiles(st) {
    var files = Array.isArray(st.files) ? st.files : [];
    $("esp-sd-meta").textContent = files.length ? files.length + " file(s) in last listing" + (st.files_truncated ? " — list truncated by the board" : "") : "No file listing yet. Ask the board for its file list.";
    var ul = $("esp-files"); ul.replaceChildren();
    files.forEach(function (f) {
      var li = el("li");
      li.appendChild(el("span", "fn", f.name));
      li.appendChild(el("span", "fm", fmtBytes(f.size)));
      var b = btn("Upload to Concap", "secondary esp-small", function () { sendCommand("upload_file", { filename: f.name }, b); });
      b.disabled = !controlsOk(); b.setAttribute("aria-label", "Upload " + f.name + " to Concap");
      li.appendChild(b); ul.appendChild(li);
    });
  }

  /* ---------- commands ---------- */
  async function sendCommand(action, extra, sourceBtn) {
    if (!controlsOk()) return;
    var body = Object.assign({ request_id: crypto.randomUUID(), action: action }, extra || {});
    if (sourceBtn) sourceBtn.disabled = true;
    var gen = S.gen;
    try {
      var r = await api("/devices/" + encodeURIComponent(S.sel) + "/commands", { method: "POST", body: body });
      if (gen !== S.gen) return;
      if (r && r.command) { S.commandNotice = r.command.id; S.commands = [r.command].concat(S.commands.filter(function (c) { return c.id !== r.command.id; })); renderCommands(); }
      alertMsg((ACTION_LABEL[action] || action) + " queued. Waiting for the board to confirm.", true);
      if (action === "upload_file") scheduleMedia(3000);
    } catch (e) { if (gen === S.gen) alertMsg("Command not queued: " + e.message); }
    finally { if (sourceBtn) sourceBtn.disabled = !controlsOk(); }
  }
  document.querySelectorAll("#esp-console [data-action]").forEach(function (b) {
    b.addEventListener("click", function () { sendCommand(b.getAttribute("data-action"), null, b); });
  });
  $("esp-settings").addEventListener("submit", function (e) {
    e.preventDefault();
    var s = {}, q = $("esp-quality"), err = $("esp-quality-error");
    err.textContent = ""; q.removeAttribute("aria-invalid");
    if ($("esp-frame-size").value) s.frame = $("esp-frame-size").value;
    if (q.value !== "") {
      var n = Number(q.value);
      if (!Number.isInteger(n) || n < 4 || n > 63) { err.textContent = "Quality must be a whole number from 4 to 63."; q.setAttribute("aria-invalid", "true"); q.focus(); return; }
      s.quality = n;
    }
    s.mirror = $("esp-mirror").checked; s.vflip = $("esp-vflip").checked;
    sendCommand("camera_settings", { settings: s }, $("esp-settings-submit"));
  });

  /* ---------- pairing ---------- */
  function showCode(resp) {
    var code = String(resp.pairing_code || "");
    S.codeExpires = resp.expires_at ? new Date(resp.expires_at) : null;
    $("esp-code-value").textContent = code;
    $("esp-code-cmd").value = JSON.stringify({ concap_url: window.location.origin, pairing_code: code });
    $("esp-code-msg").textContent = "";
    $("esp-code").hidden = false; $("esp-code").focus();
    tickCode();
  }
  function tickCode() {
    clearTimeout(S.codeTimer);
    if (!S.codeExpires) { $("esp-code-exp").textContent = "in ten minutes"; return; }
    var left = Math.round((S.codeExpires - Date.now()) / 1000);
    if (left <= 0) { hideCode(); alertMsg("The pairing code expired. Create a new one if the board did not pair."); return; }
    $("esp-code-exp").textContent = "in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    S.codeTimer = setTimeout(tickCode, 1000);
  }
  function hideCode() {
    clearTimeout(S.codeTimer); S.codeExpires = null;
    $("esp-code-value").textContent = ""; $("esp-code-cmd").value = ""; $("esp-code").hidden = true;
  }
  $("esp-code-done").addEventListener("click", hideCode);
  $("esp-code-copy").addEventListener("click", async function () {
    try { await navigator.clipboard.writeText($("esp-code-cmd").value); $("esp-code-msg").textContent = "Copied."; }
    catch (e) { $("esp-code-cmd").select(); $("esp-code-msg").textContent = "Copy failed — the command is selected, copy it manually."; }
  });
  $("esp-pair-form").addEventListener("submit", async function (e) {
    e.preventDefault();
    var name = $("esp-name"), perm = $("esp-permission"), bad = false;
    $("esp-name-error").textContent = ""; $("esp-perm-error").textContent = "";
    name.removeAttribute("aria-invalid"); perm.removeAttribute("aria-invalid");
    var v = name.value.trim();
    if (!v || v.length > 80) { $("esp-name-error").textContent = "Enter a name of 1 to 80 characters."; name.setAttribute("aria-invalid", "true"); bad = true; }
    if (!perm.checked) { $("esp-perm-error").textContent = "Confirm permission to pair this device."; perm.setAttribute("aria-invalid", "true"); bad = true; }
    if (bad) { (name.getAttribute("aria-invalid") ? name : perm).focus(); return; }
    var sb = $("esp-pair-submit"); sb.disabled = true;
    var auth = S.authGen;
    try {
      var r = await api("/devices", { method: "POST", body: { name: v, permission: true } });
      if (auth !== S.authGen) return;
      name.value = ""; perm.checked = false;
      await loadDevices();
      if (r.device) select(r.device.id);
      showCode(r);
    } catch (err) { if (auth === S.authGen) alertMsg("Could not create device: " + err.message); }
    finally { sb.disabled = false; }
  });
  $("esp-repair").addEventListener("click", async function () {
    if (!S.sel || !S.device) return;
    if (!window.confirm("Re-pair \"" + S.device.name + "\"? The board's current credential stops working immediately and it must be set up again with a new one-time code.\n\nBy continuing you also confirm you have permission to transfer and process audio and images from this device.")) return;
    var gen = S.gen;
    try {
      var r = await api("/devices/" + encodeURIComponent(S.sel) + "/pair", { method: "POST", body: { permission: true } });
      if (gen !== S.gen) return;
      showCode(r); refreshDevice();
    } catch (e) { if (gen === S.gen) alertMsg("Could not re-pair: " + e.message); }
  });
  $("esp-remove").addEventListener("click", async function () {
    if (!S.sel || !S.device) return;
    if (!window.confirm("Disconnect \"" + S.device.name + "\"? Its credential is revoked. Saved media and imported meetings stay in Concap; files on the SD card are not deleted.\n\nImportant: revoking remote access does NOT stop an SD recording already running on the board. Stop recording first while the board is online, or use the board's local controls if it is offline.")) return;
    var gen = S.gen;
    try {
      await api("/devices/" + encodeURIComponent(S.sel), { method: "DELETE" });
      if (gen !== S.gen) return;
      hideCode(); select(null); await loadDevices(); alertMsg("Device disconnected.", true);
    } catch (e) { if (gen === S.gen) alertMsg("Could not disconnect: " + e.message); }
  });

  /* ---------- live view / audio ---------- */
  async function renewLease() {
    clearTimeout(S.leaseTimer);
    if (!S.sel || (!S.viewing && !S.listening) || document.hidden) return;
    var gen = S.gen;
    try { await api("/devices/" + encodeURIComponent(S.sel) + "/view", { method: "POST", body: { camera: S.viewing, audio: S.listening } }); }
    catch (e) { if (gen === S.gen) { $("esp-live-msg").textContent = "Live view lease failed: " + e.message; stopLive(); } return; }
    if (gen === S.gen) S.leaseTimer = setTimeout(renewLease, 5000);
  }
  function releaseLease(id) {
    if (!id) return;
    api("/devices/" + encodeURIComponent(id) + "/view", { method: "POST", body: { camera: false, audio: false } }).catch(function () {});
  }
  async function pollFrame() {
    clearTimeout(S.frameTimer);
    if (!S.viewing || document.hidden) return;
    var gen = S.gen;
    try {
      var r = await api("/devices/" + encodeURIComponent(S.sel) + "/frame", { raw: true });
      if (gen !== S.gen || !S.viewing) return;
      if (r.status === 204) { if (!S.frameUrl) $("esp-frame-msg").textContent = "Waiting for a fresh frame from the board…"; }
      else {
        var url = URL.createObjectURL(await r.blob());
        if (gen !== S.gen || !S.viewing) { URL.revokeObjectURL(url); return; }
        var img = $("esp-frame"), old = S.frameUrl;
        S.frameUrl = url; img.src = url; img.alt = "Live camera preview from " + (S.device ? S.device.name : "device");
        img.hidden = false; $("esp-frame-msg").hidden = true;
        if (old) URL.revokeObjectURL(old);
      }
    } catch (e) { if (gen === S.gen) $("esp-frame-msg").textContent = "Frame unavailable: " + e.message; }
    if (gen === S.gen && S.viewing) S.frameTimer = setTimeout(pollFrame, 1000);
  }
  async function pollAudio() {
    clearTimeout(S.audioTimer);
    if (!S.listening || document.hidden) return;
    var gen = S.gen;
    try {
      var q = S.audioAfter != null ? "?after=" + encodeURIComponent(S.audioAfter) : "";
      var r = await api("/devices/" + encodeURIComponent(S.sel) + "/audio" + q, { raw: true });
      if (gen !== S.gen || !S.listening) return;
      if (r.status === 204) S.audioPrimed = true; // no backlog: play the next packet
      else {
        var seq = r.headers.get("X-Audio-Sequence");
        if (seq != null && seq !== "") S.audioAfter = seq;
        var pcm = await r.arrayBuffer();
        if (gen !== S.gen || !S.listening) return;
        if (S.audioPrimed) playPcm(pcm); // first reply may hold up to 10s of older buffered audio: skip it
        S.audioPrimed = true;
      }
    } catch (e) { if (gen === S.gen) $("esp-live-msg").textContent = "Audio unavailable: " + e.message; }
    if (gen === S.gen && S.listening) S.audioTimer = setTimeout(pollAudio, 500);
  }
  function playPcm(buf) {
    var ctx = S.audioCtx; if (!ctx || buf.byteLength < 2) return;
    var n = Math.floor(buf.byteLength / 2), dv = new DataView(buf, 0, n * 2);
    var ab = ctx.createBuffer(1, n, 16000), ch = ab.getChannelData(0);
    for (var i = 0; i < n; i++) ch[i] = dv.getInt16(i * 2, true) / 32768;
    var now = ctx.currentTime;
    if (S.audioNext < now + 0.05) S.audioNext = now + 0.15;
    if (S.audioNext - now > MAX_AUDIO_AHEAD) return; // drop to keep the queue bounded
    var src = ctx.createBufferSource(); src.buffer = ab; src.connect(ctx.destination);
    src.start(S.audioNext); S.audioNext += ab.duration;
  }
  function stopLive() {
    var had = S.viewing || S.listening, id = S.sel;
    S.viewing = false; S.listening = false;
    clearTimeout(S.leaseTimer); clearTimeout(S.frameTimer); clearTimeout(S.audioTimer);
    if (S.frameUrl) { URL.revokeObjectURL(S.frameUrl); S.frameUrl = null; }
    var img = $("esp-frame"); img.removeAttribute("src"); img.hidden = true; img.alt = "";
    var m = $("esp-frame-msg"); m.hidden = false; m.textContent = "Camera preview is off.";
    if (S.audioCtx) { S.audioCtx.close().catch(function () {}); S.audioCtx = null; }
    S.audioAfter = null; S.audioNext = 0;
    updateLiveButtons();
    if (had) releaseLease(id);
  }
  function updateLiveButtons() {
    var v = $("esp-view"), l = $("esp-listen");
    v.textContent = S.viewing ? "Stop camera preview" : "Start camera preview"; v.setAttribute("aria-pressed", S.viewing ? "true" : "false");
    l.textContent = S.listening ? "Stop listening" : "Listen live"; l.setAttribute("aria-pressed", S.listening ? "true" : "false");
    v.disabled = !controlsOk() && !S.viewing; l.disabled = !controlsOk() && !S.listening;
  }
  $("esp-view").addEventListener("click", function () {
    if (S.viewing) { S.viewing = false; if (!S.listening) return stopLive(); clearTimeout(S.frameTimer);
      if (S.frameUrl) { URL.revokeObjectURL(S.frameUrl); S.frameUrl = null; } $("esp-frame").hidden = true; $("esp-frame-msg").hidden = false; $("esp-frame-msg").textContent = "Camera preview is off."; updateLiveButtons(); renewLease(); return; }
    if (!controlsOk()) return;
    S.viewing = true; $("esp-frame-msg").textContent = "Requesting preview…"; $("esp-live-msg").textContent = "";
    updateLiveButtons(); renewLease(); pollFrame();
  });
  $("esp-listen").addEventListener("click", function () {
    if (S.listening) { S.listening = false; clearTimeout(S.audioTimer); if (S.audioCtx) { S.audioCtx.close().catch(function () {}); S.audioCtx = null; } S.audioAfter = null;
      if (!S.viewing) return stopLive(); updateLiveButtons(); renewLease(); return; }
    if (!controlsOk()) return;
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) { $("esp-live-msg").textContent = "This browser cannot play live audio."; return; }
    S.audioCtx = new Ctx(); S.audioCtx.resume().catch(function () {}); // unlocked by this click
    S.listening = true; S.audioNext = 0; S.audioPrimed = false; S.audioAfter = 0;
    $("esp-live-msg").textContent = "Buffered live audio — expect a delay of a second or more.";
    updateLiveButtons(); renewLease(); pollAudio();
  });

  /* ---------- direct USB live view ---------- */
  function confirmUsbFirmware() {
    S.usbHello = true;
    clearTimeout(S.usbHelloTimer); S.usbHelloTimer = null;
  }
  function usbFrame(type, payload, gen) {
    if (gen !== S.usbGen) return;
    if (type === 1) {
      if (payload.length < 4 || payload[0] !== 255 || payload[1] !== 216 ||
          payload[payload.length - 2] !== 255 || payload[payload.length - 1] !== 217) return;
      if (!S.usbHello) { confirmUsbFirmware(); $("esp-usb-msg").textContent = "USB camera is live."; }
      var url = URL.createObjectURL(new Blob([payload], { type: "image/jpeg" }));
      var img = $("esp-usb-frame"), old = S.usbFrameUrl;
      img.onload = function () { if (old) URL.revokeObjectURL(old); };
      img.onerror = function () { URL.revokeObjectURL(url); };
      S.usbFrameUrl = url; img.src = url; img.alt = "Live camera preview from the USB-connected ESP32-CAM";
      img.hidden = false; $("esp-usb-frame-msg").hidden = true;
      return;
    }
    if (type === 2) {
      if (payload.length < 2 || payload.length % 2 !== 0) return;
      if (!S.usbHello) { confirmUsbFirmware(); $("esp-usb-msg").textContent = "USB microphone is live."; }
      playUsbPcm(payload); return;
    }
    if (type === 3) {
      confirmUsbFirmware();
      try {
        var status = JSON.parse(new TextDecoder().decode(payload));
        var available = [];
        if (status.camera === true) available.push("camera ready");
        if (status.microphone === true) available.push("microphone ready");
        $("esp-usb-msg").textContent = available.length ? "USB connected · " + available.join(" · ") : "USB connected, but the board reports no camera or microphone.";
      } catch (_) { $("esp-usb-msg").textContent = "USB connected. Waiting for camera and microphone status…"; }
    }
  }
  function playUsbPcm(payload) {
    var ctx = S.usbAudioCtx;
    if (!ctx || payload.length < 2 || payload.length % 2 !== 0) return;
    var samples = payload.length / 2, view = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
    var audio = ctx.createBuffer(1, samples, 16000), channel = audio.getChannelData(0);
    for (var i = 0; i < samples; i++) channel[i] = view.getInt16(i * 2, true) / 32768;
    var now = ctx.currentTime;
    if (S.usbAudioNext < now + 0.03) S.usbAudioNext = now + 0.08;
    if (S.usbAudioNext - now > 1.0) return;
    var source = ctx.createBufferSource(); source.buffer = audio; source.connect(ctx.destination);
    source.start(S.usbAudioNext); S.usbAudioNext += audio.duration;
    if ($("esp-usb-msg").getAttribute("data-audio-live") !== "true") {
      $("esp-usb-msg").setAttribute("data-audio-live", "true");
      $("esp-usb-msg").textContent += " · live audio playing";
    }
  }
  function clearUsbMedia() {
    if (S.usbFrameUrl) URL.revokeObjectURL(S.usbFrameUrl);
    S.usbFrameUrl = null;
    var img = $("esp-usb-frame"); img.onload = null; img.onerror = null; img.removeAttribute("src"); img.hidden = true; img.alt = "";
    $("esp-usb-frame-msg").hidden = false; $("esp-usb-frame-msg").textContent = "Live video will appear here after the board sends its first USB camera frame.";
    if (S.usbAudioCtx) { S.usbAudioCtx.close().catch(function () {}); S.usbAudioCtx = null; }
    S.usbAudioNext = 0;
    $("esp-usb-msg").removeAttribute("data-audio-live");
  }
  async function stopUsbLive(message) {
    S.usbGen++;
    clearTimeout(S.usbHelloTimer); S.usbHelloTimer = null; S.usbHello = false;
    var link = S.usbLink; S.usbLink = null; S.usbClosing = true;
    clearUsbMedia();
    $("esp-usb-pill").textContent = "Not connected"; $("esp-usb-pill").className = "esp-pill off";
    $("esp-usb-permission").checked = false;
    $("esp-usb-connect").disabled = !S.canPair;
    $("esp-usb-disconnect").hidden = true;
    $("esp-usb-permission").disabled = false;
    if (message) $("esp-usb-msg").textContent = message;
    if (link) await link.disconnect();
    S.usbClosing = false;
  }
  $("esp-usb-connect").addEventListener("click", async function () {
    if (!S.canPair) { $("esp-usb-msg").textContent = "Sign in with your own Concap account to use a connected device."; return; }
    if (!$("esp-usb-permission").checked) { $("esp-usb-msg").textContent = "Confirm that you have permission before opening the camera or microphone."; $("esp-usb-permission").focus(); return; }
    if (!window.ConcapESP32Usb || !navigator.serial) { $("esp-usb-msg").textContent = "Direct USB live view needs Chrome or Edge on a desktop computer, on a secure site."; return; }
    var b = this, gen = ++S.usbGen;
    S.usbHello = false; clearTimeout(S.usbHelloTimer);
    b.disabled = true; $("esp-usb-msg").textContent = "Choose the ESP32-CAM USB port in the browser dialog…";
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) throw new Error("This browser cannot play live audio.");
      S.usbAudioCtx = new Ctx();
      var connectPromise = window.ConcapESP32Usb.connect(function (type, payload) { usbFrame(type, payload, gen); }, function (error) {
        if (gen === S.usbGen && !S.usbClosing) stopUsbLive(error ? "USB connection ended: " + error.message : "USB connection ended.");
      });
      S.usbAudioCtx.resume().catch(function () {});
      var link = await connectPromise;
      if (gen !== S.usbGen) { await link.disconnect(); return; }
      S.usbLink = link;
      $("esp-usb-pill").textContent = "Connected"; $("esp-usb-pill").className = "esp-pill on";
      $("esp-usb-disconnect").hidden = false;
      $("esp-usb-permission").disabled = true;
      if (!S.usbHello) {
        $("esp-usb-msg").textContent = "USB connected. Checking the board…";
        $("esp-usb-frame-msg").textContent = "Waiting for the first camera frame…";
        S.usbHelloTimer = setTimeout(function () {
          if (gen !== S.usbGen || S.usbHello || !S.usbLink) return;
          $("esp-usb-msg").textContent = "The USB port is open, but no Concap camera/audio packets have arrived. This does not mean the camera or microphone is unplugged. Close Arduino Serial Monitor if it is open. If the board still uses the original recorder sketch, ask your device administrator to prepare USB streaming once; end users do not need Arduino IDE.";
          $("esp-usb-frame-msg").textContent = "USB port open; waiting for video from the ESP32 board.";
        }, 6000);
      }
    } catch (e) {
      if (gen === S.usbGen) {
        clearUsbMedia();
        $("esp-usb-msg").textContent = e && e.name === "NotFoundError" ? "No USB port was selected." : "Could not connect to USB: " + (e.message || "unknown error");
      }
    } finally { if (gen === S.usbGen) b.disabled = false; }
  });
  $("esp-usb-disconnect").addEventListener("click", function () { stopUsbLive("USB live view disconnected."); });
  $("esp-usb-permission").addEventListener("change", function () {
    $("esp-usb-connect").disabled = !this.checked || !S.canPair;
  });
  $("esp-usb-connect").disabled = !S.canPair || !$("esp-usb-permission").checked;

  /* ---------- media ---------- */
  function scheduleMedia(ms) { clearTimeout(S.mediaTimer); S.mediaTimer = setTimeout(function () { loadMedia(true); }, ms); }
  async function loadMedia(quiet) {
    clearTimeout(S.mediaTimer);
    var id = S.sel, gen = S.gen; if (!id || document.hidden) return;
    if (!quiet) $("esp-media-status").textContent = "Loading saved media…";
    try {
      var r = await api("/media?device_id=" + encodeURIComponent(id) + "&offset=" + S.mediaOffset + "&limit=20");
      if (gen !== S.gen) return;
      S.media = Array.isArray(r.items) ? r.items : []; S.mediaTotal = Number(r.total) || 0;
      renderMedia();
      var active = S.media.some(function (m) { return m.state === "pending"; }) || (S.device && S.device.status && S.device.status.uploading);
      if (active) scheduleMedia(4000);
    } catch (e) {
      if (gen !== S.gen) return;
      $("esp-media-status").textContent = "Could not load saved media: " + e.message;
    }
  }
  function renderMedia() {
    var ul = $("esp-media"); ul.replaceChildren();
    $("esp-media-status").textContent = S.mediaTotal ? "Showing " + (S.mediaOffset + 1) + "–" + (S.mediaOffset + S.media.length) + " of " + S.mediaTotal : "Nothing saved yet. Upload a file from the SD card list to copy it here.";
    $("esp-media-prev").disabled = S.mediaOffset <= 0;
    $("esp-media-next").disabled = S.mediaOffset + S.media.length >= S.mediaTotal;
    S.media.forEach(function (m) {
      var li = el("li");
      li.appendChild(el("span", "fn", m.filename));
      li.appendChild(el("span", "esp-tag", m.kind));
      li.appendChild(el("span", "esp-tag " + m.state, m.state === "complete" ? "Saved" : "Transfer pending"));
      li.appendChild(el("span", "fm", fmtBytes(m.size) + " · " + fmtWhen(m.created_at)));
      var acts = el("span", "acts");
      if (m.state === "complete") {
        var dl = btn("Download", "secondary esp-small", function () { downloadMedia(m, dl); });
        dl.setAttribute("aria-label", "Download " + m.filename); acts.appendChild(dl);
        var isWav = m.kind === "audio" && /\.wav$/i.test(m.filename || "");
        if (isWav && m.document_id) {
          var a = el("a", "esp-small", "Open meeting" + (m.analysis_status ? " (" + m.analysis_status + ")" : ""));
          a.href = "/meetings?doc=" + encodeURIComponent(m.document_id); acts.appendChild(a);
        } else if (isWav) {
          var an = btn("Analyze as meeting", "esp-small", function () { analyze(m, an); });
          an.disabled = !S.canPair; an.setAttribute("aria-label", "Analyze " + m.filename + " as a meeting"); acts.appendChild(an);
        }
      }
      li.appendChild(acts); ul.appendChild(li);
    });
  }
  async function downloadMedia(m, b) {
    b.disabled = true; var gen = S.gen;
    try { var r = await api("/media/" + encodeURIComponent(m.id) + "/content", { raw: true }); var blob = await r.blob(); if (gen !== S.gen) return; saveBlob(blob, m.filename); }
    catch (e) { if (gen === S.gen) alertMsg("Download failed: " + e.message); }
    finally { b.disabled = false; }
  }
  async function analyze(m, b) {
    if (!window.confirm("Send \"" + m.filename + "\" to Concap's meeting transcription and analysis?")) return;
    b.disabled = true; var gen = S.gen;
    try {
      var r = await api("/media/" + encodeURIComponent(m.id) + "/analyze", { method: "POST" });
      if (gen !== S.gen) return;
      m.document_id = r.document_id; m.analysis_status = r.status; renderMedia();
      alertMsg("Analysis queued (" + r.status + ").", true);
    } catch (e) { if (gen !== S.gen) return; b.disabled = false; alertMsg("Could not start analysis: " + e.message); }
  }
  $("esp-media-prev").addEventListener("click", function () { S.mediaOffset = Math.max(0, S.mediaOffset - 20); loadMedia(); });
  $("esp-media-next").addEventListener("click", function () { S.mediaOffset += 20; loadMedia(); });
  $("esp-media-reload").addEventListener("click", function () { loadMedia(); });

  /* ---------- firmware & misc ---------- */
  $("esp-firmware").addEventListener("click", async function () {
    var b = this; b.disabled = true; var auth = S.authGen;
    try {
      var r = await api("/firmware", { raw: true });
      var fw = await r.blob(); if (auth !== S.authGen) return;
      saveBlob(fw, filenameFrom(r, "concap-esp32-addon.zip"));
      alertMsg("Administrator firmware package downloaded. A device administrator must apply it once; end users do not need Arduino IDE. Physical hardware has not been verified here.", true);
    } catch (e) { if (auth === S.authGen) alertMsg("Firmware download failed: " + e.message); }
    finally { b.disabled = false; }
  });
  $("esp-reload").addEventListener("click", function () { alertMsg(""); loadDevices(); });

  function teardown() { stopLive(); stopUsbLive("USB live view stopped."); clearTimeout(S.statusTimer); clearTimeout(S.mediaTimer); hideCode(); }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { stopLive(); stopUsbLive("USB live view stopped because this tab was hidden."); clearTimeout(S.statusTimer); clearTimeout(S.mediaTimer); }
    else if (S.sel) { refreshDevice(); loadMedia(true); }
  });
  window.addEventListener("pagehide", teardown);
  window.addEventListener("auth-changed", function () {
    teardown(); S.gen++; S.authGen++; S.canPair = false; S.devices = [];
    $("esp-usb-consent").hidden = true; $("esp-usb-connect").hidden = true;
    $("esp-usb-permission").checked = false; $("esp-preview").hidden = false;
    renderList(); loadDevices();
  });
  var logout = $("auth-logout"); if (logout) logout.addEventListener("click", function () {
    teardown(); S.canPair = false; $("esp-usb-consent").hidden = true; $("esp-usb-connect").hidden = true;
    $("esp-usb-permission").checked = false; $("esp-preview").hidden = false;
  }, true);

  renderDevice(); updateLiveButtons();
  loadDevices();
})();
