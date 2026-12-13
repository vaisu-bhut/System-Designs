FROM --platform=linux/amd64 python:3.12-slim
WORKDIR /app
# requirements.lock: the exact, audited versions (see its header)
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.txt -c requirements.lock
COPY fetch.py .
CMD ["python3", "fetch.py"]
