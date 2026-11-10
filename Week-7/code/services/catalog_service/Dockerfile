# --platform=linux/amd64 is required: Mac Apple Silicon builds ARM64 by
# default, but Fargate in us-east-1 runs AMD64. Without this flag the
# container crashes on startup with "exec format error".
FROM --platform=linux/amd64 python:3.12-slim

WORKDIR /app

# curl added for the container health check - python:3.12-slim does not
# include it by default (same issue hit in Week 4).
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
