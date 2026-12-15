"""State-machine incremental JSON parser and structural repairer for streaming LLM tokens."""
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


class PartialJsonError(ValueError):
    """Raised when partial JSON input cannot be repaired into a JSON container."""


@dataclass(frozen=True)
class PartialJsonSnapshot:
    """Validated partial JSON snapshot derived from an incomplete token stream."""

    raw_length: int
    repaired_text: str
    parsed_value: Any
    is_complete: bool
    open_depth: int
    repairs_applied: Tuple[str, ...]
    completion_confidence: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "raw_length": self.raw_length,
            "repaired_text": self.repaired_text,
            "parsed_value": self.parsed_value,
            "is_complete": self.is_complete,
            "open_depth": self.open_depth,
            "repairs_applied": list(self.repairs_applied),
            "completion_confidence": round(self.completion_confidence, 4),
        }


_FENCE_START_RE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?")
_FENCE_END_RE = re.compile(r"\n?\s*```\s*$")


def _strip_markdown_fences(text: str) -> Tuple[str, bool]:
    stripped = _FENCE_START_RE.sub("", text, count=1)
    changed = stripped != text
    stripped2 = _FENCE_END_RE.sub("", stripped, count=1)
    if stripped2 != stripped:
        changed = True
    # Also skip leading prose before first '{' or '[' if present
    for idx, ch in enumerate(stripped2):
        if ch in ("{", "["):
            if idx > 0:
                return stripped2[idx:], True
            return stripped2, changed
        if not ch.isspace():
            # Allow prose prefix before JSON root
            brace_idx = stripped2.find("{")
            bracket_idx = stripped2.find("[")
            candidates = [i for i in (brace_idx, bracket_idx) if i != -1]
            if candidates:
                return stripped2[min(candidates) :], True
            break
    return stripped2, changed


def _trim_incomplete_string_escape(buf: str) -> Tuple[str, Optional[str]]:
    """Trim trailing unfinished backslash or \\uXXXX escape at end of an open string."""
    if not buf:
        return buf, None
    # Count consecutive trailing backslashes
    bs_count = 0
    idx = len(buf) - 1
    while idx >= 0 and buf[idx] == "\\":
        bs_count += 1
        idx -= 1
    if bs_count % 2 == 1:
        return buf[:-1], "trim_trailing_backslash"

    # Check incomplete \uXXXX within last 5 chars
    tail = buf[-5:]
    u_pos = tail.rfind("\\u")
    if u_pos != -1:
        hex_part = tail[u_pos + 2 :]
        if len(hex_part) < 4 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
            cut = len(buf) - (len(tail) - u_pos)
            # Ensure the backslash wasn't escaped
            prev_bs = 0
            p = cut - 1
            while p >= 0 and buf[p] == "\\":
                prev_bs += 1
                p -= 1
            if prev_bs % 2 == 0:
                return buf[:cut], "trim_incomplete_unicode_escape"
    return buf, None


def _repair_trailing_token(text: str, stack: List[str], incomplete_key_policy: str) -> Tuple[str, List[str]]:
    repairs: List[str] = []
    s = text.rstrip()
    if not s:
        return s, repairs

    # Complete partial boolean/null literals outside strings
    for lit in ("true", "false", "null"):
        for prefix_len in range(1, len(lit)):
            pref = lit[:prefix_len]
            if s.endswith(pref):
                prev_idx = len(s) - prefix_len - 1
                if prev_idx < 0 or s[prev_idx] in (" ", "\t", "\n", "\r", ":", ",", "["):
                    s = s + lit[prefix_len:]
                    repairs.append(f"complete_{lit}")
                    break

    # Fix incomplete trailing numbers like "-", "12.", "1e", "1e-", "1e+"
    num_match = re.search(r"([:\[,]\s*)(-?\d+(?:\.\d*)?[eE][+-]?|-?\d+\.|-)\s*$", s)
    if num_match:
        tok = num_match.group(2)
        prefix = s[: num_match.start(2)]
        if tok == "-":
            s = prefix + "null"
            repairs.append("replace_dangling_minus")
        elif tok.endswith("."):
            s = s[:-1]
            repairs.append("trim_trailing_decimal")
        else:
            # exponent without digits
            s = re.sub(r"[eE][+-]?$", "", s)
            repairs.append("trim_incomplete_exponent")

    # Handle dangling object key or colon: {"a": 1, "b":   or {"a": 1, "b"
    if stack and stack[-1] == "{":
        # Case 1: ends with ":" after a key
        colon_m = re.search(r'([,{]\s*"(?:\\.|[^"\\])*"\s*:\s*)$', s)
        if colon_m:
            if incomplete_key_policy == "null":
                s = s + "null"
                repairs.append("fill_dangling_colon_null")
            else:
                # Strip from comma if comma preceded, else keep empty inside {
                lead = s[: colon_m.start()].rstrip()
                if s[colon_m.start()].strip() == ",":
                    s = lead
                else:
                    s = "{"
                repairs.append("drop_dangling_key_colon")
        else:
            # Case 2: ends with a key string right after { or , without ':'
            key_m = re.search(r'([,{]\s*)"(?:\\.|[^"\\])*"\s*$', s)
            if key_m:
                delim = key_m.group(1).strip()
                if delim == ",":
                    s = s[: key_m.start()].rstrip()
                else:
                    s = s[: key_m.start() + len(key_m.group(1))].rstrip()
                repairs.append("drop_dangling_key")

    # Strip trailing comma before closing containers
    stripped_comma = s.rstrip()
    if stripped_comma.endswith(","):
        s = stripped_comma[:-1].rstrip()
        repairs.append("strip_trailing_comma")

    return s, repairs


def repair_partial_json(
    text: str,
    incomplete_key_policy: str = "omit",
) -> PartialJsonSnapshot:
    """Repair an incomplete JSON string into a valid parsed snapshot and confidence score."""
    if incomplete_key_policy not in ("omit", "null"):
        raise PartialJsonError("incomplete_key_policy must be 'omit' or 'null'.")

    raw_len = len(text)
    cleaned, fenced = _strip_markdown_fences(text)
    if not cleaned.strip():
        raise PartialJsonError("No JSON content available yet.")

    # Fast path: already valid complete JSON
    if not fenced:
        try:
            parsed = json.loads(cleaned)
            return PartialJsonSnapshot(
                raw_length=raw_len,
                repaired_text=cleaned,
                parsed_value=parsed,
                is_complete=True,
                open_depth=0,
                repairs_applied=(),
                completion_confidence=1.0,
            )
        except json.JSONDecodeError:
            pass
    else:
        try:
            parsed = json.loads(cleaned)
            return PartialJsonSnapshot(
                raw_length=raw_len,
                repaired_text=cleaned,
                parsed_value=parsed,
                is_complete=True,
                open_depth=0,
                repairs_applied=("strip_markdown_fence",),
                completion_confidence=1.0,
            )
        except json.JSONDecodeError:
            pass

    repairs: List[str] = ["strip_markdown_fence"] if fenced else []
    stack: List[str] = []
    in_string = False
    escaped = False

    for ch in cleaned:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                stack.append("{")
            elif ch == "[":
                stack.append("[")
            elif ch == "}" and stack and stack[-1] == "{":
                stack.pop()
            elif ch == "]" and stack and stack[-1] == "[":
                stack.pop()

    repaired = cleaned
    if in_string:
        repaired, esc_fix = _trim_incomplete_string_escape(repaired)
        if esc_fix:
            repairs.append(esc_fix)
        repaired = repaired + '"'
        repairs.append("close_open_string")

    open_depth = len(stack)
    repaired, tail_repairs = _repair_trailing_token(repaired, stack, incomplete_key_policy)
    repairs.extend(tail_repairs)

    # Re-scan stack after tail repairs in case braces changed
    closers = "".join("}" if c == "{" else "]" for c in reversed(stack))
    if closers:
        repaired = repaired + closers
        repairs.append(f"close_containers_{len(closers)}")

    try:
        parsed = json.loads(repaired)
    except json.JSONDecodeError as exc:
        raise PartialJsonError(f"Unable to repair partial JSON: {exc.msg}") from exc

    # Confidence heuristic: 1.0 when complete, penalized by open depth & structural repairs
    penalty = (0.12 * open_depth) + (0.08 * len(repairs))
    confidence = max(0.15, min(0.98, 1.0 - penalty))

    return PartialJsonSnapshot(
        raw_length=raw_len,
        repaired_text=repaired,
        parsed_value=parsed,
        is_complete=False,
        open_depth=open_depth,
        repairs_applied=tuple(repairs),
        completion_confidence=confidence,
    )


class StreamingJsonParser:
    """Stateful chunk accumulator emitting valid PartialJsonSnapshot objects on each token."""

    def __init__(self, incomplete_key_policy: str = "omit") -> None:
        if incomplete_key_policy not in ("omit", "null"):
            raise PartialJsonError("incomplete_key_policy must be 'omit' or 'null'.")
        self.incomplete_key_policy = incomplete_key_policy
        self._buffer: List[str] = []
        self._last_snapshot: Optional[PartialJsonSnapshot] = None

    @property
    def buffer_text(self) -> str:
        return "".join(self._buffer)

    def reset(self) -> None:
        self._buffer.clear()
        self._last_snapshot = None

    def feed(self, chunk: str) -> Optional[PartialJsonSnapshot]:
        """Append a token chunk and return the latest valid partial JSON snapshot."""
        self._buffer.append(chunk)
        text = self.buffer_text
        try:
            snap = repair_partial_json(text, incomplete_key_policy=self.incomplete_key_policy)
            self._last_snapshot = snap
            return snap
        except PartialJsonError:
            return self._last_snapshot
