#!/usr/bin/env sh
# Satoshi's Bag miner for macOS/Linux with Python 3.10+.
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
exec .venv/bin/python miner.py "$@"
