# --platform=linux/amd64 required: Mac Apple Silicon builds ARM64 by
# default, Fargate in us-east-1 runs AMD64. Without this flag the
# container crashes on startup with "exec format error" (same issue
# every week since Week 4).
FROM --platform=linux/amd64 python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8001

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8001/health || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
