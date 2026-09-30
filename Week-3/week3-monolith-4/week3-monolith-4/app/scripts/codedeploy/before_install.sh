#!/bin/bash
set -e

echo "[BeforeInstall] Stopping monolith service..."
systemctl stop monolith 2>/dev/null || true

#~dk
#echo "[BeforeInstall] Backing up .env if it exists..."
#if [ -f /opt/app/.env ]; then
#    cp /opt/app/.env /tmp/.env.backup
#fi

echo "[BeforeInstall] Done."
