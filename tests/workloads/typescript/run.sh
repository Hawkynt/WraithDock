#!/usr/bin/env bash
set -euo pipefail
tsc --strict --outDir out hello.ts && node out/hello.js
