#!/bin/sh
# Start llama-server with settings taken from environment variables, so every
# knob is visible in the ECS task definition and in your spec.
set -e

MODEL_PATH="${MODEL_PATH:-/models/model.gguf}"
LLAMA_PARALLEL="${LLAMA_PARALLEL:-4}"
LLAMA_CTX="${LLAMA_CTX:-8192}"
LLAMA_THREADS="${LLAMA_THREADS:-4}"
LLAMA_PORT="${LLAMA_PORT:-8080}"
LLAMA_GPU_LAYERS="${LLAMA_GPU_LAYERS:-0}"
# Host-memory prompt cache (--cache-ram). Its default, 8192 MiB, is the whole
# task: it grew about 57 MB per distinct prompt until the server evicted the
# memory-mapped model, re-read it from disk for every token and slowed to
# 0.2 tokens/s (Week 12 gauntlet on Fargate). Off: each slot still reuses its
# own prompt prefix, and the gateway has its own response cache.
LLAMA_CACHE_RAM="${LLAMA_CACHE_RAM:-0}"

GPU_FLAGS=""
if [ "${LLAMA_GPU_LAYERS}" -gt 0 ] 2>/dev/null; then
  GPU_FLAGS="--n-gpu-layers ${LLAMA_GPU_LAYERS} --flash-attn on --cont-batching"
fi

echo "{\"component\":\"inference\",\"event\":\"starting\",\"parallel\":${LLAMA_PARALLEL},\"ctx_total\":${LLAMA_CTX},\"ctx_per_slot\":$((LLAMA_CTX / LLAMA_PARALLEL)),\"threads\":${LLAMA_THREADS},\"gpu_layers\":${LLAMA_GPU_LAYERS},\"cache_ram_mib\":${LLAMA_CACHE_RAM}}"

exec /app/llama-server \
  --model "${MODEL_PATH}" \
  --host 0.0.0.0 \
  --port "${LLAMA_PORT}" \
  --parallel "${LLAMA_PARALLEL}" \
  --ctx-size "${LLAMA_CTX}" \
  --threads "${LLAMA_THREADS}" \
  --cache-ram "${LLAMA_CACHE_RAM}" \
  --metrics \
  --jinja \
  --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0.0 \
  --chat-template-kwargs '{"enable_thinking":false}' \
  ${GPU_FLAGS} \
  ${LLAMA_EXTRA_ARGS}
