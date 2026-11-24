---
name: Arduino build environment
description: A container-specific constraint when verifying ESP32 firmware
---

The Nix Arduino CLI package can launch through a bubblewrap FHS wrapper that
does not work inside this workspace container. Its underlying CLI executable
can run normally without that wrapper.

**Why:** The wrapper failed before the CLI started; running the underlying
executable allowed official Espressif core installation and an actual compile.
This is a development-tool launch limitation, not a firmware TLS problem.

**How to apply:** Inspect the installed package's wrapper/init script to locate
its underlying executable rather than guessing a store path. Keep downloaded
board cores/toolchains in ignored build caches and remove large temporary SDK
caches after verification. Do not weaken firmware certificate verification.
