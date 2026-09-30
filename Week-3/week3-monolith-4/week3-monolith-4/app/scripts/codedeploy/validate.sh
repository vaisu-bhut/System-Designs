#!/bin/bash
set -e

echo "[ValidateService] Hitting /health on localhost..."

# Retry up to 6 times (30s total) - uvicorn may take a moment on cold start
for i in {1..6}; do
    RESPONSE=$(curl -sf --max-time 5 http://localhost:8000/health 2>/dev/null || true)
    STATUS=$(echo "$RESPONSE" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('status',''))" 2>/dev/null || true)

    if [ "$STATUS" = "ok" ] || [ "$STATUS" = "degraded" ]; then
        echo "[ValidateService] Health check passed: status=$STATUS"
        echo "$RESPONSE" | python3 -m json.tool
        exit 0
    fi

    echo "[ValidateService] Attempt $i: status='$STATUS' — retrying in 5s..."
    sleep 5
done

echo "[ValidateService] FAILED - /health did not return ok or degraded after 30s"
echo "Last response: $RESPONSE"
journalctl -u monolith --no-pager -n 30
exit 1
