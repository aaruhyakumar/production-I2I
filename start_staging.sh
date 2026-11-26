#!/usr/bin/env bash
echo "========================================================"
echo "  Starting Ink2Insights Staging Server (Supabase Staging)"
echo "========================================================"
echo ""

export APP_ENV=staging
export PORT=5001
export DEMO_MODE=0

echo "Server running at: http://localhost:5001/"
echo "Environment: ${APP_ENV}"
echo ""

if [ -f ".venv/bin/python" ]; then
    .venv/bin/python backend/app.py
else
    python3 backend/app.py
fi
