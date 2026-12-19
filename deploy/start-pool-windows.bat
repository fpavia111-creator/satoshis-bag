@echo off
REM Run the Satoshi's Bag pool on this Windows PC.
REM Needs Python 3.10+ (python.org, tick "Add python.exe to PATH").
REM To let miners outside your network reach it, run a tunnel in a second
REM window (see deploy\README.md), e.g.:  cloudflared tunnel --url http://localhost:8080
cd /d "%~dp0\..\pool"
if not exist .venv (
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
.venv\Scripts\python server.py --host 127.0.0.1 --port 8080 --trust-proxy --puzzle 71 --share-bits 16 --network mainnet --db "%USERPROFILE%\satoshisbag-pool.sqlite"
pause
