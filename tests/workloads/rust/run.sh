#!/usr/bin/env bash
set -euo pipefail
rustup toolchain list | grep -q stable || rustup default stable >/dev/null 2>&1
cargo run --quiet --release
