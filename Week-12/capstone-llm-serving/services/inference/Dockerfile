ARG BASE_IMAGE=ghcr.io/ggml-org/llama.cpp:server-b12973
FROM --platform=linux/amd64 ${BASE_IMAGE}
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
