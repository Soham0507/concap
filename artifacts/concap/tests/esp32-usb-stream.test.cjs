const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "../frontend/esp32-usb.js"), "utf8");
const window = {};
vm.runInNewContext(source, { window, Uint8Array, DataView, TextEncoder, TextDecoder, Object, Error });

function packet(type, payload) {
  const frame = new Uint8Array(9 + payload.length);
  frame.set([67, 67, 65, 80, type], 0);
  new DataView(frame.buffer).setUint32(5, payload.length, true);
  frame.set(payload, 9);
  return frame;
}

test("USB decoder reconstructs split frames and multiple packets", () => {
  const received = [];
  const decoder = window.ConcapESP32Usb.createDecoder((type, payload) => received.push([type, [...payload]]));
  const a = packet(2, new Uint8Array([1, 0, 2, 0]));
  const b = packet(3, new TextEncoder().encode('{"camera":true}'));
  const all = new Uint8Array(3 + a.length + b.length);
  all.set([9, 8, 7]); all.set(a, 3); all.set(b, 3 + a.length);

  decoder.push(all.slice(0, 7));
  decoder.push(all.slice(7, 16));
  decoder.push(all.slice(16));

  assert.deepEqual(received, [
    [2, [1, 0, 2, 0]],
    [3, [...new TextEncoder().encode('{"camera":true}')]]
  ]);
});

test("USB decoder skips invalid packet types and oversized payloads", () => {
  const received = [];
  const decoder = window.ConcapESP32Usb.createDecoder((type, payload) => received.push([type, [...payload]]));
  const invalid = packet(9, new Uint8Array([1, 2]));
  const tooLarge = packet(1, new Uint8Array(0));
  new DataView(tooLarge.buffer).setUint32(5, 512 * 1024 + 1, true);
  const good = packet(2, new Uint8Array([3, 0]));
  const all = new Uint8Array(invalid.length + tooLarge.length + good.length);
  all.set(invalid); all.set(tooLarge, invalid.length); all.set(good, invalid.length + tooLarge.length);
  decoder.push(all);
  assert.deepEqual(received, [[2, [3, 0]]]);
});

test("USB decoder rejects an excessive buffered chunk instead of retaining it", () => {
  const decoder = window.ConcapESP32Usb.createDecoder(() => {});
  assert.throws(() => decoder.push(new Uint8Array(1024 * 1024 + 1)), /safety limit/);
  decoder.clear();
});

test("Web Serial opens the selected port, requests DTR, and sends bounded start/stop commands", async () => {
  const written = [];
  const signals = [];
  let opened = null, closed = false;
  const port = {
    open: async (options) => { opened = options; },
    setSignals: async (value) => signals.push(value),
    close: async () => { closed = true; },
    readable: new ReadableStream({ start() {}, cancel() {} }),
    writable: new WritableStream({ write: (value) => written.push(new TextDecoder().decode(value)) })
  };
  window.navigator = { serial: { requestPort: async () => port } };
  const link = await window.ConcapESP32Usb.connect(() => {}, () => {});
  await link.disconnect();

  assert.equal(opened.baudRate, 921600);
  assert.deepEqual(signals.map((item) => item.dataTerminalReady), [true, false]);
  assert.deepEqual(written, ['{"concap_usb_stream":"start"}\n', '{"concap_usb_stream":"stop"}\n']);
  assert.equal(closed, true);
});

test("ESP32 page exposes USB live viewing without device selection", () => {
  const html = fs.readFileSync(path.join(__dirname, "../frontend/esp32.html"), "utf8");
  const js = fs.readFileSync(path.join(__dirname, "../frontend/esp32.js"), "utf8");
  const usb = html.indexOf('id="esp-usb-live"');
  const consoleStart = html.indexOf('id="esp-console"');
  assert.ok(usb >= 0 && usb < consoleStart);
  assert.match(html, /id="esp-usb-permission"/);
  assert.match(html, /id="esp-usb-connect"/);
  assert.match(html, /live feed is not recorded or saved/);
  const admin = html.indexOf("For device administrators: prepare firmware once");
  assert.ok(admin > consoleStart);
  assert.ok(html.indexOf('id="esp-firmware"') > admin);
  assert.match(html, /end users do not need Arduino IDE/i);
  assert.match(js, /The USB port is open, but no Concap camera\/audio packets have arrived/);
  assert.doesNotMatch(html + js, /USB camera is not connected\./);
  assert.match(html, /after the board sends its first USB camera frame/);
});
