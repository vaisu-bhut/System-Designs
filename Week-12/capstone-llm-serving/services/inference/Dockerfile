ARG BASE_IMAGE=ghcr.io/ggml-org/llama.cpp:server-b12973
FROM --platform=linux/amd64 ${BASE_IMAGE}
COPY entrypoint.sh /entrypoint.sh
# A Windows checkout (core.autocrlf=true) writes this file with CRLF endings,
# and "#!/bin/sh\r" is no interpreter: strip them, whoever builds the image.
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
