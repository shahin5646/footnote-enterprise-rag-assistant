"""Incremental sentence splitter for validated streaming (architecture §6).

Zero model imports. Protects SEC filing abbreviations (Inc., Corp., p. 23),
decimal figures ($209.6), and parenthesized percentages ((6)%) from false splits.
"""

from __future__ import annotations

import re

# Abbreviations before a space that must NOT terminate a sentence.
_NO_SPLIT_ABBREVS: frozenset[str] = frozenset(
    {
        "inc.",
        "corp.",
        "co.",
        "ltd.",
        "llc.",
        "l.p.",
        "u.s.",
        "p.",
        "pp.",
        "no.",
        "fig.",
        "sec.",
        "e.g.",
        "i.e.",
        "vs.",
        "mr.",
        "ms.",
        "dr.",
    }
)

# Trailing citation tag(s) permitted immediately after terminal punctuation (e.g. "...in 2025. [P1]" or ".[P1]").
_TRAILING_CITATION_PREFIX = re.compile(r"^\s*(?:\[P?\d+(?:\s*,\s*P?\d+)*\]\s*)+")
# Partial bracketed citation still streaming right after terminal punctuation.
_PARTIAL_CITATION_PREFIX = re.compile(r"^\s*(?:\[P?\d+(?:\s*,\s*P?\d+)*\]\s*)*\[[^\]]{0,30}$")


class SentenceSplitter:
    """Incrementally buffers streamed tokens and emits complete sentences."""

    def __init__(self) -> None:
        self._buffer: str = ""

    def feed(self, token: str) -> list[str]:
        """Consume a token fragment and return zero or more completed sentences."""
        if not token:
            return []
        self._buffer += token
        return self._drain_complete()

    def flush(self) -> list[str]:
        """Flush any remaining buffered text at end-of-stream."""
        rem = self._buffer.strip()
        self._buffer = ""
        return [rem] if rem else []

    def _is_protected_boundary(self, text: str, punct_idx: int) -> bool:
        """Return True if the punctuation at punct_idx is inside a non-terminal construct."""
        ch = text[punct_idx]
        if ch != ".":
            return False

        # Decimal numbers like "$209.6" or "3.14": digit immediately before AND after '.'
        if (
            punct_idx > 0
            and punct_idx + 1 < len(text)
            and text[punct_idx - 1].isdigit()
            and text[punct_idx + 1].isdigit()
        ):
            return True

        # Common parenthesized negative/percent fragment "(6)%": dot inside/before is protected
        # Note: "(6)%." IS terminal; "(6)% next" has no dot so not visited; check "p. 23" / "Inc."
        # Extract the whitespace-delimited token ending at punct_idx (inclusive).
        start = punct_idx
        while start > 0 and not text[start - 1].isspace():
            start -= 1
        token_lower = text[start : punct_idx + 1].lstrip("\"'([{").lower()

        if token_lower in _NO_SPLIT_ABBREVS:
            return True

        # Multi-part initials like "U.S." or "a.m." followed by another letter/dot without space
        if punct_idx + 1 < len(text) and text[punct_idx + 1].isalpha():
            return True

        # Period immediately followed by closing paren/bracket or percent without sentence break
        return punct_idx + 1 < len(text) and text[punct_idx + 1] in ",;:%"

    def _drain_complete(self) -> list[str]:
        completed: list[str] = []
        i = 0
        buf = self._buffer

        while i < len(buf):
            ch = buf[i]
            if ch not in ".!?":
                i += 1
                continue

            if self._is_protected_boundary(buf, i):
                i += 1
                continue

            # Advance past optional closing quotes/parens (e.g. '".', ')."')
            end = i + 1
            while end < len(buf) and buf[end] in "\"')]}":
                end += 1

            # Wait for at least one whitespace character after boundary (or trailing citation markers)
            # before committing the split so decimals/abbreviations at token edges never mis-split.
            if end >= len(buf):
                break

            rest = buf[end:]
            if rest[0].isspace() or rest[0] == "[":
                # Wait until at least one non-space character arrives after '.' so " [P1]" never tears off.
                if not rest.strip() or _PARTIAL_CITATION_PREFIX.match(rest):
                    break

                # If complete citation markers follow the period (e.g. "2025. [P1]"), keep them attached.
                m_cit = _TRAILING_CITATION_PREFIX.match(rest)
                if m_cit:
                    after_cit = rest[m_cit.end() :]
                    if not after_cit:
                        # End of current chunk; wait for next token or flush() so citations stay attached.
                        break
                    split_at = end + m_cit.end()
                    sentence = buf[:split_at].strip()
                    if sentence:
                        completed.append(sentence)
                    buf = buf[split_at:].lstrip()
                    i = 0
                    continue

                if rest[0] == "[":
                    i += 1
                    continue

                sentence = buf[:end].strip()
                if sentence:
                    completed.append(sentence)
                buf = buf[end:].lstrip()
                i = 0
                continue

            i += 1

        self._buffer = buf
        return completed


def split_sentences(text: str) -> list[str]:
    """Split complete text into validated streaming sentences cleanly."""
    splitter = SentenceSplitter()
    out = splitter.feed(text)
    out.extend(splitter.flush())
    return out
