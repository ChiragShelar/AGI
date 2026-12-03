#!/usr/bin/env bash
# Supervisor for the Amber backend. If the process dies (including a simulated crash from
# the UI) it is restarted, and Amber recovers its jobs from the database on startup.
# A reset request (state/RESET) wipes state and regenerates the project data first.
cd "$(dirname "$0")/.."
PY=.venv/bin/python
[ -d data/project_alpha ] || $PY scripts/generate_data.py
while true; do
  if [ -f state/RESET ]; then
    echo "[supervisor] resetting demo state"
    rm -f state/RESET state/amber.db* state/checkpoints.db*
    $PY scripts/generate_data.py > /dev/null
  fi
  $PY -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
  code=$?
  if [ $code -eq 0 ] || [ $code -eq 130 ]; then break; fi
  echo "[supervisor] backend exited with code $code; restarting in 1s"
  sleep 1
done
