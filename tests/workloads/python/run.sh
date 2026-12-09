#!/usr/bin/env bash
set -euo pipefail
python -m venv .venv && .venv/bin/python -c 'import sys; assert sys.prefix.endswith(".venv")'
pipx --version >/dev/null
python hello.py
