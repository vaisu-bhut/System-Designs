"""Fit a conversation into the model's context window, and the reasoning
into the answer's token budget.

A llama-server slot holds ctx-size / parallel tokens (2048 on the CPU pool),
and that budget is shared by the prompt and the answer. A long conversation
would otherwise fail every turn with "context length exceeded", so the oldest
turns are dropped first (a sliding window), leaving room for the answer.

With thinking on, reasoning tokens count against max_tokens as well; a 2B
model can reason until the limit and never answer, so the reasoning gets a
budget of its own (thinking_budget) that always leaves room for the answer.

Token counts are estimated, conservatively: Qwen needs about 4 characters per
token for English prose and about 3.3 for code, and the chat template adds a
few tokens around each message. An underestimate would let the prompt crowd
out the answer, or be refused by llama-server; an overestimate only drops one
old turn earlier than necessary.
"""
import math
from typing import List, Optional, Tuple

CHARS_PER_TOKEN = 3.5
TOKENS_PER_MESSAGE = 6      # <|im_start|>role ... <|im_end|> around each message
MIN_ANSWER_TOKENS = 64      # a prompt that leaves less than this is refused
SAFETY_TOKENS = 16


def message_tokens(text: str) -> int:
    return int(math.ceil(len(text) / CHARS_PER_TOKEN)) + TOKENS_PER_MESSAGE


def fit_context(messages: List[dict], system_prompt: str, ctx_tokens: int,
                max_tokens: int) -> Tuple[Optional[List[dict]], int]:
    """Return (the newest messages that fit, how many older ones were dropped).

    Room is kept for the answer: max_tokens, but never more than half the
    context, so a big max_tokens cannot squeeze the conversation down to one
    message. The kept part starts with a user turn. Returns (None, 0) when
    even the newest message does not fit with a minimal answer.
    """
    answer_room = max(MIN_ANSWER_TOKENS, min(max_tokens, ctx_tokens // 2))
    budget = ctx_tokens - answer_room - SAFETY_TOKENS
    used = message_tokens(system_prompt)
    kept: List[dict] = []
    for msg in reversed(messages):
        cost = message_tokens(msg["content"])
        if kept and used + cost > budget:
            break
        kept.append(msg)
        used += cost
    kept.reverse()
    # The model must see a conversation that starts with the user speaking.
    while len(kept) > 1 and kept[0]["role"] != "user":
        used -= message_tokens(kept.pop(0)["content"])
    if not any(m["role"] == "user" for m in kept):
        return None, 0
    if used > ctx_tokens - MIN_ANSWER_TOKENS - SAFETY_TOKENS:
        return None, 0
    return kept, len(messages) - len(kept)


def thinking_budget(max_tokens: int, requested: Optional[int]) -> int:
    """Reasoning tokens a thinking request may spend before llama-server ends
    the thought (reasoning_budget_tokens): what the client asked for, by
    default half of max_tokens, but never so many that no room is left for
    the answer (MIN_ANSWER_TOKENS, or half of a smaller max_tokens)."""
    answer_room = min(MIN_ANSWER_TOKENS, max_tokens // 2)
    want = max_tokens // 2 if requested is None else requested
    return max(0, min(want, max_tokens - answer_room))
