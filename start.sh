#!/usr/bin/env bash
set -euo pipefail

# VitalOptima One-Command Local Setup & Launch Script
# Usage:
#   ./start.sh           # Initialize environment, verify DB, and start Streamlit on :8501
#   ./start.sh --check   # Verify setup, DB readiness, and NFR performance without starting server
#   ./start.sh --test    # Run full automated test suite with backend coverage report

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

MODE="${1:-run}"

# Load local .env if present (never prints secrets)
if [ -f ".env" ]; then
    set -a
    # shellcheck disable=SC1091
    source ".env"
    set +a
fi

export APP_ENV="${APP_ENV:-development}"
export SEED_DEMO_USERS="${SEED_DEMO_USERS:-true}"

# Select Python runtime: active venv -> local .venv/venv -> system python3
if [ -n "${VIRTUAL_ENV:-}" ] && command -v python >/dev/null 2>&1; then
    PYTHON_BIN="python"
elif [ -x ".venv/bin/python" ]; then
    PYTHON_BIN=".venv/bin/python"
elif [ -x "venv/bin/python" ]; then
    PYTHON_BIN="venv/bin/python"
else
    if ! command -v python3 >/dev/null 2>&1; then
        echo "Error: python3 is required (>= 3.11)." >&2
        exit 1
    fi
    if ! python3 -c "import streamlit, ortools, sklearn, pandas, plotly" >/dev/null 2>&1; then
        echo "[VitalOptima] Creating virtual environment in .venv and installing dependencies..."
        python3 -m venv .venv
        .venv/bin/python -m pip install --upgrade pip
        .venv/bin/python -m pip install -r requirements.txt
        PYTHON_BIN=".venv/bin/python"
    else
        PYTHON_BIN="python3"
    fi
fi

# Ensure dependencies are available if an existing venv was incomplete
if ! "$PYTHON_BIN" -c "import streamlit, ortools, sklearn, pandas, plotly" >/dev/null 2>&1; then
    echo "[VitalOptima] Installing requirements.txt into active Python environment..."
    "$PYTHON_BIN" -m pip install -r requirements.txt
fi

echo "[VitalOptima] Initializing database schema and baseline records..."
"$PYTHON_BIN" -c "from db.database import init_db; init_db()"

echo "[VitalOptima] Running storage readiness probe..."
"$PYTHON_BIN" scripts/db_readiness.py

case "$MODE" in
    --check)
        echo "[VitalOptima] Running NFR performance benchmark..."
        "$PYTHON_BIN" scripts/benchmark_nfr.py
        ;;
    --test)
        echo "[VitalOptima] Running full pytest suite with backend coverage..."
        "$PYTHON_BIN" -m pytest --cov=services --cov=models --cov=db --cov=src --cov=localization --cov-report=term-missing
        ;;
    run|"")
        PORT="${APP_PORT:-8501}"
        echo "[VitalOptima] Launching dashboard at http://localhost:${PORT} (APP_ENV=${APP_ENV})..."
        exec "$PYTHON_BIN" -m streamlit run app.py --server.port="$PORT" --server.headless=true
        ;;
    *)
        echo "Usage: ./start.sh [--check|--test]" >&2
        exit 2
        ;;
esac
