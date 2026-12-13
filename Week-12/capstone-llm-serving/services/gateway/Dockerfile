FROM --platform=linux/amd64 python:3.12-slim
WORKDIR /app
# requirements.lock pins the exact versions that passed the tests and
# pip-audit, so a deploy ships what was tested.
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.txt -c requirements.lock
COPY *.py .
# Not root: the gateway needs no privileges (port 8000, writes no files).
RUN useradd --system --uid 10001 --no-create-home gateway
USER gateway
EXPOSE 8000
# ONE uvicorn worker on purpose. The gateway is async and I/O bound, and any
# per-process state you add would be duplicated per worker (the Week 3
# per-worker cache problem again). Scale with more tasks.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-keep-alive", "75"]
