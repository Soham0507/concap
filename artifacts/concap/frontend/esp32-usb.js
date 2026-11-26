/* Bounded decoder and Web Serial transport for the ESP32 USB live-view frames. */
(function (root) {
  "use strict";

  var MAGIC = [67, 67, 65, 80]; // "CCAP"
  var LIMITS = { 1: 512 * 1024, 2: 8192, 3: 256 };

  function indexOfMagic(bytes) {
    outer: for (var i = 0; i <= bytes.length - MAGIC.length; i++) {
      for (var j = 0; j < MAGIC.length; j++) if (bytes[i + j] !== MAGIC[j]) continue outer;
      return i;
    }
    return -1;
  }

  function createDecoder(onPacket) {
    var pending = new Uint8Array(0);
    return {
      push: function (chunk) {
        if (!(chunk instanceof Uint8Array)) chunk = new Uint8Array(chunk);
        if (pending.length + chunk.length > 1024 * 1024) {
          pending = new Uint8Array(0);
          throw new Error("USB stream buffer exceeded its safety limit.");
        }
        var combined = new Uint8Array(pending.length + chunk.length);
        combined.set(pending); combined.set(chunk, pending.length); pending = combined;
        while (pending.length >= 9) {
          var marker = indexOfMagic(pending);
          if (marker < 0) { pending = pending.slice(Math.max(0, pending.length - 3)); return; }
          if (marker) pending = pending.slice(marker);
          if (pending.length < 9) return;
          var type = pending[4];
          var length = new DataView(pending.buffer, pending.byteOffset + 5, 4).getUint32(0, true);
          if (!Object.prototype.hasOwnProperty.call(LIMITS, type) || length > LIMITS[type]) {
            pending = pending.slice(1);
            continue;
          }
          if (pending.length < 9 + length) return;
          var payload = pending.slice(9, 9 + length);
          pending = pending.slice(9 + length);
          onPacket(type, payload);
        }
      },
      clear: function () { pending = new Uint8Array(0); }
    };
  }

  async function connect(onPacket, onEnd) {
    if (!root.navigator || !root.navigator.serial) {
      throw new Error("Direct USB live view needs Chrome or Edge on a desktop computer.");
    }
    var port = await root.navigator.serial.requestPort();
    await port.open({ baudRate: 921600 });
    var reader = null, writer = null, closed = false, readTask = null;
    var decoder = createDecoder(onPacket);
    try {
      await port.setSignals({ dataTerminalReady: true });
      writer = port.writable.getWriter();
      await writer.write(new TextEncoder().encode('{"concap_usb_stream":"start"}\n'));
      writer.releaseLock(); writer = null;
      reader = port.readable.getReader();
    } catch (error) {
      if (writer) { try { writer.releaseLock(); } catch (_) {} }
      try { await port.close(); } catch (_) {}
      throw error;
    }
    readTask = (async function () {
      var error = null;
      try {
        while (!closed) {
          var result = await reader.read();
          if (result.done) break;
          if (result.value) decoder.push(result.value);
        }
      } catch (err) { error = err; }
      if (!closed && typeof onEnd === "function") onEnd(error);
    })();
    return {
      port: port,
      disconnect: async function () {
        if (closed) return;
        closed = true;
        try {
          var stopWriter = port.writable && port.writable.getWriter();
          if (stopWriter) {
            await stopWriter.write(new TextEncoder().encode('{"concap_usb_stream":"stop"}\n'));
            stopWriter.releaseLock();
          }
        } catch (_) {}
        try { await port.setSignals({ dataTerminalReady: false }); } catch (_) {}
        try { if (reader) await reader.cancel(); } catch (_) {}
        try { if (readTask) await readTask; } catch (_) {}
        if (reader) { try { reader.releaseLock(); } catch (_) {} }
        decoder.clear();
        try { await port.close(); } catch (_) {}
      }
    };
  }

  root.ConcapESP32Usb = { createDecoder: createDecoder, connect: connect };
})(typeof window !== "undefined" ? window : globalThis);
