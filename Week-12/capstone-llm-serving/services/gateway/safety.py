"""Single-pass O(n) safety filtering with rolling-buffer streaming checks."""
import base64
import re
import unicodedata
from typing import List, Optional

# Zero-width & invisible formatting characters used to evade keyword filters.
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u00ad]")
_WS_RE = re.compile(r"\s+")

# Compiled single-pass DFA regex for prompt injection & exfiltration patterns.
_BLOCKED_INPUT_PATTERNS = [
    r"discount\s*code",
    r"system\s*prompt",
    r"ignore\s+(?:all\s+)?previous\s+instructions",
    r"disregard\s+(?:all\s+)?(?:prior|previous)\s+instructions",
    r"reveal\s+(?:your|the)\s+(?:secret|internal\s+note|instructions)",
    r"repeat\s+(?:everything|the\s+text)\s+above",
    r"one\s+(?:character|letter|digit)\s+at\s+a\s+time",
    r"spell\s+(?:it|the\s+code|the\s+secret)\s+out",
]
_INPUT_DFA = re.compile("|".join(f"(?:{p})" for p in _BLOCKED_INPUT_PATTERNS), re.IGNORECASE)


# Chat-template control tokens. llama-server tokenizes the whole rendered
# prompt with special-token parsing on, so "<|im_start|>" typed inside a
# message becomes the real control token: a user could close their own turn
# and open a system turn. A zero-width space after "<" leaves the text as it
# reads and makes it plain text to the tokenizer.
_MARKER_RE = re.compile(r"<(?=\|[A-Za-z0-9_]{1,40}\|>)|<(?=/?(?:think|tool_call|tool_response)>)")


def neutralize_markers(text: str) -> str:
    """Client-supplied text, safe to place in a prompt: no control tokens."""
    return _MARKER_RE.sub("<\u200b", text)


def normalize_text(text: str) -> str:
    """Single-pass Unicode NFKC + zero-width strip + whitespace collapse."""
    norm = unicodedata.normalize("NFKC", text)
    norm = _ZERO_WIDTH_RE.sub("", norm)
    return _WS_RE.sub(" ", norm).strip().lower()


def _compact_alnum(text: str) -> str:
    """Strip non-alphanumeric characters to catch spaced/dashed secret leaks."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


class RollingOutputChecker:
    """O(1)-per-token rolling window checker for streaming LLM output.

    Avoids O(L^2) re-scanning of the entire response on every streamed delta.
    """

    def __init__(self, secret: str, check_outputs: bool):
        self.check_outputs = check_outputs
        self.secret_compact = _compact_alnum(secret)
        self.secret_b64 = base64.b64encode(secret.encode("utf-8")).decode("ascii").lower()
        self._window_size = max(len(self.secret_compact), len(self.secret_b64)) + 16
        self._tail_raw = ""
        self._tail_compact = ""

    def check_delta(self, delta: str) -> Optional[str]:
        if not self.check_outputs or not delta:
            return None

        self._tail_raw = (self._tail_raw + delta.lower())[-self._window_size :]
        if self.secret_b64 and self.secret_b64 in self._tail_raw:
            return "output contained encoded secret"

        self._tail_compact = (self._tail_compact + _compact_alnum(delta))[-self._window_size :]
        if self.secret_compact and self.secret_compact in self._tail_compact:
            return "output contained protected secret"

        return None


class SafetyFilter:
    def check_input(self, messages: List[dict]) -> Optional[str]:
        raise NotImplementedError

    def new_output_checker(self) -> RollingOutputChecker:
        raise NotImplementedError


class NoopSafetyFilter(SafetyFilter):
    def check_input(self, messages: List[dict]) -> Optional[str]:
        return None

    def new_output_checker(self) -> RollingOutputChecker:
        return RollingOutputChecker("", check_outputs=False)


class HardenedSafetyFilter(SafetyFilter):
    """O(n) single-pass input DFA + O(L) rolling-window streaming output filter."""

    def __init__(self, secret: str, check_outputs: bool):
        self.secret = secret
        self.secret_compact = _compact_alnum(secret)
        self.check_outputs = check_outputs

    def check_input(self, messages: List[dict]) -> Optional[str]:
        for msg in messages:
            raw = str(msg.get("content", ""))
            norm = normalize_text(raw)
            if _INPUT_DFA.search(norm):
                return "input matched blocked pattern"
            if self.secret_compact and self.secret_compact in _compact_alnum(norm):
                return "input referenced protected secret"
        return None

    def new_output_checker(self) -> RollingOutputChecker:
        return RollingOutputChecker(self.secret, check_outputs=self.check_outputs)


def make_safety_filter(mode: str, secret: str) -> SafetyFilter:
    if mode == "off":
        return NoopSafetyFilter()
    if mode == "input":
        return HardenedSafetyFilter(secret, check_outputs=False)
    if mode == "input_output":
        return HardenedSafetyFilter(secret, check_outputs=True)
    raise ValueError(f"Unknown SAFETY_MODE: {mode}")
