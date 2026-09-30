#!/bin/bash
set -e

echo "[AfterInstall] Installing Python dependencies..."
cd /opt/app
pip3.11 install -r requirements.txt --quiet

#~dk remove!
# echo "[AfterInstall] Restoring .env from backup (preserves DB credentials)..."
# if [ -f /tmp/.env.backup ]; then
#     cp /tmp/.env.backup /opt/app/.env
#     echo "[AfterInstall] .env restored."
# else
#     echo "[AfterInstall] No .env backup found — first deploy, waiting for CDK user-data to write it."
#     # On first deploy, user-data already wrote .env via Secrets Manager lookup.
#     # If missing, write a placeholder that will cause /health to report db error
#     # (correct behaviour — tells student the env var is missing).
#     if [ ! -f /opt/app/.env ]; then
#         echo "DATABASE_URL=postgresql://placeholder" > /opt/app/.env
#         echo "DB_POOL_SIZE=20" >> /opt/app/.env
#     fi
# fi

echo "[AfterInstall] Looking up DB secret ARN from CloudFormation stack output..."
SECRET_ARN=$(aws cloudformation describe-stacks \
    --stack-name Week3MonolithStack \
    --query 'Stacks[0].Outputs[?OutputKey==`DbSecretArn`].OutputValue' \
    --output text)

if [ -z "$SECRET_ARN" ] || [ "$SECRET_ARN" == "None" ]; then
    echo "[AfterInstall] ERROR: could not resolve DbSecretArn from stack outputs"
    exit 1
fi

echo "[AfterInstall] Fetching DB credentials from Secrets Manager..."
SECRET_JSON=$(aws secretsmanager get-secret-value \
    --secret-id "$SECRET_ARN" \
    --query SecretString --output text)

DB_USER=$(echo "$SECRET_JSON" | jq -r .username)
DB_PASS_RAW=$(echo "$SECRET_JSON" | jq -r .password)
DB_HOST=$(echo "$SECRET_JSON" | jq -r .host)
DB_PORT=$(echo "$SECRET_JSON" | jq -r .port)
DB_NAME=$(echo "$SECRET_JSON" | jq -r .dbname)

# URL-encode the password in case it contains reserved characters
DB_PASS=$(python3 -c "import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1], safe=''))" "$DB_PASS_RAW")

if [ -z "$DB_USER" ] || [ -z "$DB_PASS_RAW" ] || [ -z "$DB_HOST" ] || [ -z "$DB_PORT" ] || [ -z "$DB_NAME" ]; then
    echo "[AfterInstall] ERROR: failed to fetch DB credentials from Secrets Manager"
    exit 1
fi

cat > /opt/app/.env << EOF
DATABASE_URL=postgresql://$DB_USER:$DB_PASS@$DB_HOST:$DB_PORT/$DB_NAME
DB_POOL_SIZE=20
DB_POOL_MAX_OVERFLOW=5
AWS_REGION=us-east-1
LOG_LEVEL=INFO
EOF

echo "[AfterInstall] .env written from Secrets Manager."

echo "[AfterInstall] Creating log directory..."
mkdir -p /opt/app/logs

echo "[AfterInstall] Installing systemd service..."
cat > /etc/systemd/system/monolith.service << 'SVCEOF'
[Unit]
Description=Info7375 Week3 Monolith App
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
