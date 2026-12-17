"""A fake llama-server for fault-injection tests.

Speaks the same streaming format as llama-server's /v1/chat/completions
(OpenAI chunks, a final chunk with `timings`, then [DONE]) and exposes
/health, /metrics and /slots. Behavior is controlled through FakeLlama:

  slots         concurrent generations; extra requests wait ("deferred")
  token_s       seconds between tokens (decode speed)
  ttft_s        delay before the first token (prefill)
  mode          ok | error500 | loading | drop_after | hang
  drop_after    with mode=drop_after: close the connection after N tokens
  crash_every   with mode=drop_after: crash only every Nth request (0: all)
  text          answer to stream word by word (default: "tok0 tok1 ...");
                ends with finish_reason "stop" when the words run out
  thinking_tokens  reasoning tokens sent first when the request asks for
                thinking (chat_template_kwargs.enable_thinking); capped by
                the request's reasoning_budget_tokens, and counted against
                max_tokens, as llama-server does

The last request's messages are kept in `last_messages`, its body in `last_body`.
POST /fault {"mode": "..."} switches the mode while it runs (the UI's fault bench).

Run standalone (the UI's failure-state bench uses this):
  python tests/fake_llama.py --port 8090 --token-s 0.05 [--mode drop_after --drop-after 30]
                             [--text-file answer.md]
"""
import argparse
import asyncio
import json
import threading
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Route


MODES = ("ok", "error500", "loading", "drop_after", "hang")


class FakeLlama:
    def __init__(self, slots=4, token_s=0.02, ttft_s=0.05, mode="ok", drop_after=5, text=None,
                 thinking_tokens=3, crash_every=0, prompt_tokens_per_char=0.25, report_usage=True,
                 thinking_text=None):
        self.slots = slots
        self.token_s = token_s
        self.ttft_s = ttft_s
        self.mode = mode
        self.drop_after = drop_after
        self.crash_every = crash_every
        self.words = text.split(" ") if text else None
        self.thinking_tokens = thinking_tokens
        self.thinking_words = thinking_text.split(" ") if thinking_text else None
        # Prose is ~4 characters per token; Qwen gives every digit its own (1.0).
        self.prompt_tokens_per_char = prompt_tokens_per_char
        # llama-server b12973 streams no "usage": the counts come in "timings".
        self.report_usage = report_usage
        self.last_messages = None
        self.last_body = None
        self.processing = 0
        self.deferred = 0
        self.started = 0
        self.completed = 0
        self.cancelled = 0
        self._sem = None

    def sem(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.slots)
        return self._sem

    def app(self) -> Starlette:
        fake = self

        async def health(request: Request):
            if fake.mode == "loading":
                return JSONResponse({"error": {"code": 503, "message": "Loading model"}}, status_code=503)
            return JSONResponse({"status": "ok"})

        async def metrics(request: Request):
            return PlainTextResponse(
                "# HELP llamacpp:requests_processing Number of requests processing\n"
                "# TYPE llamacpp:requests_processing gauge\n"
                "llamacpp:requests_processing {}\n"
                "# HELP llamacpp:requests_deferred Number of requests deferred\n"
                "# TYPE llamacpp:requests_deferred gauge\n"
                "llamacpp:requests_deferred {}\n".format(fake.processing, fake.deferred))

        async def slots(request: Request):
            # The fields llama-server b12973 shows, other users' details included
            return JSONResponse([{"id": i, "n_ctx": 2048, "is_processing": i < fake.processing,
                                  "id_task": 100 + i, "n_prompt_tokens": 143,
                                  "params": {"temperature": 0.7, "seed": 42, "max_tokens": 200},
                                  "next_token": [{"n_decoded": 78, "n_remain": 122}]}
                                 for i in range(fake.slots)])

        async def chat(request: Request):
            body = await request.json()
            if fake.mode == "error500":
                return JSONResponse({"error": {"code": 500, "message": "boom"}}, status_code=500)
            if fake.mode == "loading":
                return JSONResponse({"error": {"code": 503, "message": "Loading model"}}, status_code=503)
            max_tokens = int(body.get("max_tokens", 16))
            prompt_chars = sum(len(m.get("content", "")) for m in body.get("messages", []))
            fake.last_messages = body.get("messages")
            fake.last_body = body
            thinking = bool((body.get("chat_template_kwargs") or {}).get("enable_thinking"))
            n_think = min(fake.thinking_tokens, max_tokens) if thinking else 0
            budget = body.get("reasoning_budget_tokens")
            if thinking and budget is not None and int(budget) >= 0:
                n_think = min(n_think, int(budget))
            words = fake.words

            async def gen():
                fake.deferred += 1
                async with fake.sem():
                    fake.deferred -= 1
                    fake.processing += 1
                    fake.started += 1
                    crash = fake.mode == "drop_after" and (
                        fake.crash_every <= 1 or fake.started % fake.crash_every == 0)
                    t0 = time.time()
                    sent = 0
                    try:
                        if fake.mode == "hang":
                            await asyncio.sleep(3600)
                        await asyncio.sleep(fake.ttft_s)
                        t1 = time.time()
                        for i in range(n_think):
                            thought = "thought{} ".format(i) if fake.thinking_words is None else \
                                fake.thinking_words[i % len(fake.thinking_words)] + " "
                            chunk = {"choices": [{"index": 0, "finish_reason": None,
                                                  "delta": {"reasoning_content": thought}}]}
                            yield "data: {}\n\n".format(json.dumps(chunk))
                            await asyncio.sleep(fake.token_s)
                        finish = "length"
                        for i in range(max_tokens - n_think):
                            if crash and sent >= fake.drop_after:
                                raise ConnectionAbortedError("fake crash")
                            if words is not None and i >= len(words):
                                finish = "stop"
                                break
                            piece = "tok{} ".format(i) if words is None else (
                                words[i] + (" " if i < len(words) - 1 else ""))
                            chunk = {"choices": [{"index": 0, "finish_reason": None,
                                                  "delta": {"content": piece}}]}
                            yield "data: {}\n\n".format(json.dumps(chunk))
                            sent += 1
                            await asyncio.sleep(fake.token_s)
                        t2 = time.time()
                        n_prompt = max(1, int(prompt_chars * fake.prompt_tokens_per_char))
                        final = {"choices": [{"index": 0, "finish_reason": finish, "delta": {}}],
                                 "timings": {"prompt_n": n_prompt, "cache_n": 0,
                                             "prompt_ms": (t1 - t0) * 1000,
                                             "predicted_n": sent + n_think,
                                             "predicted_ms": max(1.0, (t2 - t1) * 1000)}}
                        if fake.report_usage:
                            final["usage"] = {"completion_tokens": sent + n_think, "prompt_tokens": n_prompt}
                        yield "data: {}\n\n".format(json.dumps(final))
                        yield "data: [DONE]\n\n"
                        fake.completed += 1
                    except (asyncio.CancelledError, GeneratorExit):
                        fake.cancelled += 1
                        raise
                    finally:
                        fake.processing -= 1

            return StreamingResponse(gen(), media_type="text/event-stream")

        async def fault(request: Request):
            mode = (await request.json()).get("mode")
            if mode not in MODES:
                return JSONResponse({"error": "mode must be one of " + ", ".join(MODES)}, status_code=400)
            fake.mode = mode
            return JSONResponse({"mode": fake.mode})

        return Starlette(routes=[
            Route("/health", health), Route("/metrics", metrics), Route("/slots", slots),
            Route("/v1/chat/completions", chat, methods=["POST"]), Route("/fault", fault, methods=["POST"]),
        ])


class ServerThread:
    """Run an ASGI app with uvicorn in a background thread on a free port."""

    def __init__(self, app, port: int):
        self.port = port
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error",
                                                    lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self):
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started and time.time() < deadline:
            time.sleep(0.02)
        return self

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=5)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--slots", type=int, default=4)
    ap.add_argument("--token-s", type=float, default=0.05)
    ap.add_argument("--ttft-s", type=float, default=0.2)
    ap.add_argument("--mode", default="ok", choices=MODES)
    ap.add_argument("--drop-after", type=int, default=5)
    ap.add_argument("--crash-every", type=int, default=0)
    ap.add_argument("--text-file", default=None, help="stream this file's words as the answer")
    args = ap.parse_args()
    text = None
    if args.text_file:
        with open(args.text_file, encoding="utf-8") as f:
            text = f.read()
    fake = FakeLlama(slots=args.slots, token_s=args.token_s, ttft_s=args.ttft_s, mode=args.mode,
                     drop_after=args.drop_after, text=text, crash_every=args.crash_every)
    uvicorn.run(fake.app(), host="127.0.0.1", port=args.port, log_level="warning")
