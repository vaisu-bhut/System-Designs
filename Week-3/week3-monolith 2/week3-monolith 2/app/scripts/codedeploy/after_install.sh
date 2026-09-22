#!/bin/bash
set -e

echo "[AfterInstall] Installing Python dependencies..."
cd /opt/app
pip3.11 install -r requirements.txt --quiet

echo "[AfterInstall] Restoring .env from backup (preserves DB credentials)..."
if [ -f /tmp/.env.backup ]; then
    cp /tmp/.env.backup /opt/app/.env
    echo "[AfterInstall] .env restored."
else
    echo "[AfterInstall] No .env backup found — first deploy, waiting for CDK user-data to write it."
    # On first deploy, user-data already wrote .env via Secrets Manager lookup.
    # If missing, write a placeholder that will cause /health to report db error
    # (correct behaviour — tells student the env var is missing).
    if [ ! -f /opt/app/.env ]; then
        echo "DATABASE_URL=postgresql://placeholder" > /opt/app/.env
        echo "DB_POOL_SIZE=20" >> /opt/app/.env
    fi
fi

echo "[AfterInstall] Creating log directory..."
mkdir -p /opt/app/logs

echo "[AfterInstall] Installing systemd service..."
cat > /etc/systemd/system/monolith.service << 'SVCEOF'
[Unit]
Description=CS5892 Week3 Monolith App
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/app
EnvironmentFile=/opt/app/.env
ExecStart=/usr/local/bin/uvicorn main:app --host 0.0.0.0 --port 8000 --workers 2
Restart=always
RestartSec=5
StandardOutput=append:/opt/app/logs/app.log
StandardError=append:/opt/app/logs/app.log

[Install]
WantedBy=multi-user.target
SVCEOF

systemctl daemon-reload
systemctl enable monolith

echo "[AfterInstall] Done."
