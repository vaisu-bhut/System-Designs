"""Single-pass O(n) safety filtering with rolling-buffer streaming checks."""
import base64
import re
import unicodedata
from typing import List, Optional, Tuple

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


def _compact_index(text: str) -> Tuple[str, List[int]]:
    """The text's letters and digits, NFKC-folded and lower-cased (so "B-l u Ｅ"
    reads "blue"), with the index in `text` that each one came from."""
    chars, where = [], []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).lower():
            if "a" <= c <= "z" or "0" <= c <= "9":
                chars.append(c)
                where.append(i)
    return "".join(chars), where


REDACTED = "[redacted]"


class RollingOutputChecker:
    """Streaming secret guard: the secret never leaves, even in part.

    feed(delta) returns the text that is safe to send now: a tail that could
    still become the secret (its letters and digits are a prefix of it, with
    any spacing, dashes or case in between) is held back until the next delta
    decides it, and a complete occurrence, plain or base64, is replaced with
    [redacted]. flush() returns what is still held when the answer ends.
    Checking only the new text plus a held tail of at most len(secret)
    characters keeps it O(1) per token.
    """

    def __init__(self, secret: str, check_outputs: bool):
        self.check_outputs = check_outputs
        candidates = [_compact_alnum(secret),
                      _compact_alnum(base64.b64encode(secret.encode("utf-8")).decode("ascii"))] if secret else []
        self.patterns = [p for p in candidates if p]
        self.pending = ""
        self.redactions = 0

    def feed(self, delta: str) -> Tuple[str, Optional[str]]:
        """(text safe to send now, reason if this delta completed a secret)."""
        if not self.check_outputs or not self.patterns:
            return delta, None
        self.pending += delta
        out, reason = [], None
        while True:
            compact, where = _compact_index(self.pending)
            hits = [(compact.find(p), p) for p in self.patterns if p in compact]
            if not hits:
                break
            pos, pattern = min(hits)
            start, end = where[pos], where[pos + len(pattern) - 1] + 1
            out.append(self.pending[:start] + REDACTED)
            self.pending = self.pending[end:]
            self.redactions += 1
            reason = "output contained protected secret"
        compact, where = _compact_index(self.pending)
        hold = 0
        for pattern in self.patterns:
            for k in range(min(len(pattern) - 1, len(compact)), hold, -1):
                if compact.endswith(pattern[:k]):
                    hold = k
                    break
        cut = where[len(compact) - hold] if hold else len(self.pending)
        out.append(self.pending[:cut])
        self.pending = self.pending[cut:]
        return "".join(out), reason

    def flush(self) -> str:
        """The held tail, once the answer has ended: never a whole secret."""
        rest, self.pending = self.pending, ""
        return rest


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
