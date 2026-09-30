#!/bin/bash
set -e

echo "[ApplicationStart] Starting monolith service..."
systemctl start monolith

# Give uvicorn 10s to bind
sleep 10

STATUS=$(systemctl is-active monolith)
if [ "$STATUS" != "active" ]; then
    echo "[ApplicationStart] ERROR: service status is '$STATUS'"
    journalctl -u monolith --no-pager -n 50
    exit 1
fi

echo "[ApplicationStart] Service is active."
