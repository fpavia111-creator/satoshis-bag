@echo off
REM Satoshi's Bag miner for Windows, for people who have Python installed.
REM (Everyone else: download SatoshisBag-Miner-Windows.exe from the GitHub Releases page.)
cd /d "%~dp0"
if not exist .venv (
  echo First run: setting up...
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
.venv\Scripts\python miner.py %*
pause
