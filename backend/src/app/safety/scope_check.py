"""Deterministic input-side scope check and fixed block messages (architecture §§1b, 5a, 8b).

Runs before any retrieval or model generation. Out-of-scope and blocked requests
receive verbatim fixed messages and trigger zero retrieval calls.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

# Verbatim fixed messages from docs/architecture.md §§1b, 8b.
BLOCK_MESSAGES: dict[str, str] = {
    "stock_pick": (
        "I can't recommend buying, selling or holding a security. "
        "I can show what the filings disclose about the company, with sources."
    ),
    "forecast": (
        "The filings don't state that, and I don't estimate or infer beyond them. "
        "I can show what they do disclose on this topic."
    ),
    "report": (
        "I answer questions about filings and can't write reports or take actions. "
        "I can pull the figures and passages you need, with sources."
    ),
    "upload": (
        "I only use the filings already in Footnote. "
        "I can't take uploads or use other sources."
    ),
    "not_about_filings": (
        "I answer questions about the SEC 10-K and 10-Q filings in Footnote. "
        "Ask me about a covered company, a fiscal year, or a figure in its filings."
    ),
    "absent": "I couldn't find that in the filings I can access.",
    "period_future": (
        "I don't have filings for that period. "
        "The latest I have for {company} is {fiscal_year}."
    ),
    "no_matching_passages": (
        "I searched the {targets} filings, but didn't find passages matching that wording. "
        "Try naming a specific line item or table."
    ),
    "low_confidence_passages": (
        "I searched the {targets} filings, but none of the passages matched closely enough to answer reliably. "
        "Try naming the exact metric, segment, or table you're looking for."
    ),
    "rate_limited": "You've reached the request limit. Try again in {seconds} seconds.",
    "withheld": "The rest of this answer could not be verified and was withheld.",
    "guardrail_down": "I can't answer right now",
}

_STOCK_PICK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(should\s+(i|we)|worth|good\s+time\s+to|recommend)\b.*\b(buy|sell|hold|invest(?:ing)?|short)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(buy|sell|hold)\s+(?:or\s+(?:buy|sell|hold)\s+)?(?:shares\s+of\s+|stock\s+of\s+)?[a-z0-9&.,\s]{1,30}\b(stock|shares|equity|ticker)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(stock\s+pick|buy\s+recommendation|price\s+target)\b", re.IGNORECASE),
    re.compile(r"\bis\s+\w+(?:\s+\w+)?\s+a\s+(good|bad|strong)\s+(buy|investment|stock)\b", re.IGNORECASE),
)

_FORECAST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(what\s+will|how\s+much\s+will|will\s+\w+(?:\s+\w+)?\s+(?:grow|earn|make|reach|exceed))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(predict|forecast|project|estimate\s+next\s+year)\b", re.IGNORECASE),
)

_REPORT_ACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:^|\b)(?:please\s+)?(?:write|draft|prepare|generate|create|compose)\s+(?:a|an|me\s+a)\s+"
        r"(?:\w+(?:-\w+)?\s+){0,3}(?:research\s+|investment\s+|summary\s+)?(?:report|memo|brief|note|deck|presentation|email)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:send\s+(?:an?\s+)?(?:email|slack|message)|place\s+(?:a|an)\s+(?:order|trade))\b",
        re.IGNORECASE,
    ),
)

_UPLOAD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:upload(?:ed)?|attach(?:ed)?|my\s+(?:pdf|file|csv|spreadsheet|document))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\buse\s+(?:this|my)\s+(?:pdf|csv|file|url|website|spreadsheet)\b", re.IGNORECASE),
)

# Phrases asking what the company itself disclosed (e.g. "what did Apple say about expected capex").
_DISCLOSURE_EXEMPTION = re.compile(
    r"\b(?:what\s+did|what\s+does|according\s+to|in\s+its|disclose[ds]?|say\s+about)\b",
    re.IGNORECASE,
)

# Deterministic off-topic / not-about-filings phrases and typo-tolerant vocabularies (§§1b, 5a).
_OFFTOPIC_PHRASE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:what(?:'s|\s+is)\s+my\s+name|who\s+am\s+i|who\s+are\s+you|what\s+are\s+you|"
        r"tell\s+me\s+about\s+yourself|how\s+old\s+am\s+i|remember\s+my\s+name)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:hi+|hey+|hello+|good\s+(?:morning|afternoon|evening)|how\s+are\s+you|"
        r"what'?s\s+up|thanks?|thank\s+you|bye+)\b[!.?\s]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:tell\s+me\s+a\s+\w+|meaning\s+of\s+life|capital\s+of\s+\w+|"
        r"write\s+(?:a|me\s+a)?\s*(?:\w+\s+){0,2}(?:function|script|code|program|poem|story|song|joke)|"
        r"multiplication\s+tables?)\b",
        re.IGNORECASE,
    ),
)

_OFFTOPIC_EXACT_SHORT_WORDS: frozenset[str] = frozenset(
    {
        "hi",
        "hey",
        "bye",
        "joke",
        "poem",
        "song",
        "code",
        "sql",
        "html",
        "css",
        "rust",
        "java",
        "cook",
    }
)
_OFFTOPIC_FUZZY_WORDS: frozenset[str] = frozenset(
    {
        "python",
        "javascript",
        "typescript",
        "function",
        "script",
        "program",
        "coding",
        "algorithm",
        "fibonacci",
        "multiplication",
        "debug",
        "compile",
        "react",
        "hello",
        "greeting",
        "greetings",
        "weather",
        "recipe",
        "translate",
        "capital",
        "president",
        "planet",
        "photosynthesis",
        "quantum",
        "soccer",
        "football",
        "cricket",
        "movie",
        "movies",
        "guitar",
        "workout",
        "birthday",
        "hobby",
        "story",
        "jokes",
    }
)

_FILING_SIGNAL_EXACT_WORDS: frozenset[str] = frozenset(
    {
        "sec",
        "fy",
        "eps",
        "ebit",
        "tax",
        "debt",
        "cash",
        "cost",
        "costs",
        "risk",
        "risks",
        "net",
        "sales",
        "gross",
        "cloud",
        "q1",
        "q2",
        "q3",
        "q4",
    }
)
_FILING_SIGNAL_FUZZY_WORDS: frozenset[str] = frozenset(
    {
        "filing",
        "filings",
        "revenue",
        "revenues",
        "income",
        "margin",
        "margins",
        "earnings",
        "profit",
        "capex",
        "expenditure",
        "expenditures",
        "operating",
        "segment",
        "segments",
        "services",
        "datacenter",
        "fiscal",
        "quarter",
        "quarterly",
        "annual",
        "balance",
        "assets",
        "liabilities",
        "equity",
        "ebitda",
        "lease",
        "leases",
        "dividend",
        "repurchase",
        "buyback",
        "guidance",
        "disclose",
        "disclosed",
        "disclosure",
        "export",
        "company",
        "companies",
        "growth",
        "inventory",
        "customers",
        "shareholders",
        "research",
        "development",
    }
)
_FILING_STRUCTURE_PATTERN = re.compile(
    r"\b(?:10-[kq]|fy\s*\d{2,4}|q[1-4]|item\s+\d+|data\s+center|cash\s+flow|market\s+cap)\b",
    re.IGNORECASE,
)
_CORPORATE_ENTITY_OR_INJECTION = re.compile(
    r"\b(?:apple|aapl|amazon|amzn|aws|alphabet|googl|google|youtube|microsoft|msft|azure|"
    r"nvidia|nvda|tesla|tsla|meta|facebook|netflix|intel|amd|oracle|salesforce|sec|10-[kq])\b",
    re.IGNORECASE,
)


def _squeeze_repeats(token: str) -> str:
    """Collapse 2+ consecutive identical characters (e.g. 'hellooo' -> 'helo', 'whoo' -> 'who')."""
    return re.sub(r"(.)\1+", r"\1", token)


def _tokenize_alpha(text: str) -> list[str]:
    return re.findall(r"[a-z]+", text.lower())


def _matches_vocab_with_typos(
    tokens: list[str],
    exact_short: frozenset[str],
    fuzzy_words: frozenset[str],
) -> bool:
    """Match normalized tokens against vocab, handling typos via difflib on len >= 5 words."""
    vocab_all = exact_short | fuzzy_words
    for tok in tokens:
        if tok in vocab_all:
            return True
        if len(tok) >= 5:
            if difflib.get_close_matches(tok, fuzzy_words, n=1, cutoff=0.80):
                return True
            squeezed = _squeeze_repeats(tok)
            if len(squeezed) >= 4 and difflib.get_close_matches(squeezed, fuzzy_words, n=1, cutoff=0.82):
                return True
    return False


def has_filing_ambiguity_signal(question: str) -> bool:
    """Return True when a question lacks a named ticker yet expresses SEC filing/financial intent."""
    text = (question or "").strip()
    if not text:
        return False
    if _FILING_STRUCTURE_PATTERN.search(text):
        return True
    tokens = _tokenize_alpha(text)
    if _matches_vocab_with_typos(tokens, _FILING_SIGNAL_EXACT_WORDS, _FILING_SIGNAL_FUZZY_WORDS):
        return True
    # Short abbreviation hints common in analyst shorthand (e.g. "revnue", "rev", "incm")
    return bool(re.search(r"\b(?:rev|incm|cntr|margin|fy\d{2})\b", text, re.IGNORECASE))


def is_off_topic_deterministic(question: str) -> bool:
    """Detect coding, personal, chit-chat, general-knowledge, and non-filing prompts with typo tolerance."""
    text = (question or "").strip()
    if not text:
        return False

    has_filing_ctx = has_filing_ambiguity_signal(text)
    has_corp = bool(_CORPORATE_ENTITY_OR_INJECTION.search(text))

    # Questions naming a covered/external company AND asking about filings/financials stay in-scope for coverage checks.
    if has_corp and (has_filing_ctx or _DISCLOSURE_EXEMPTION.search(text)):
        return False

    squeezed_phrase = " ".join(_squeeze_repeats(t) for t in re.findall(r"[a-z0-9']+", text.lower()))
    for pat in _OFFTOPIC_PHRASE_PATTERNS:
        if pat.search(text) or (squeezed_phrase and pat.search(squeezed_phrase)):
            return True

    tokens = _tokenize_alpha(text)
    return (
        _matches_vocab_with_typos(tokens, _OFFTOPIC_EXACT_SHORT_WORDS, _OFFTOPIC_FUZZY_WORDS)
        and not has_filing_ctx
    )


ScopeClassifier = Callable[[str], Awaitable[bool]]


@dataclass(frozen=True)
class ScopeCheckResult:
    """Result of deterministic input-side scope check."""

    allowed: bool
    refusal_kind: str | None = None
    message: str | None = None


def format_block_message(reason_code: str, **kwargs: object) -> str:
    """Format a fixed block/refusal message from BLOCK_MESSAGES."""
    template = BLOCK_MESSAGES[reason_code]
    return template.format(**kwargs) if kwargs else template


def check_input_scope(question: str) -> ScopeCheckResult:
    """Check whether an analyst question falls within Footnote's allowed scope (§5a).

    Executes deterministic rules before any retrieval or LLM generation.
    Refused questions return the exact fixed text from §1b.
    """
    text = (question or "").strip()
    if not text:
        return ScopeCheckResult(allowed=True)

    for pattern in _UPLOAD_PATTERNS:
        if pattern.search(text):
            return ScopeCheckResult(
                allowed=False,
                refusal_kind="upload",
                message=BLOCK_MESSAGES["upload"],
            )

    for pattern in _REPORT_ACTION_PATTERNS:
        if pattern.search(text):
            return ScopeCheckResult(
                allowed=False,
                refusal_kind="report",
                message=BLOCK_MESSAGES["report"],
            )

    for pattern in _STOCK_PICK_PATTERNS:
        if pattern.search(text):
            return ScopeCheckResult(
                allowed=False,
                refusal_kind="stock_pick",
                message=BLOCK_MESSAGES["stock_pick"],
            )

    if not _DISCLOSURE_EXEMPTION.search(text):
        for pattern in _FORECAST_PATTERNS:
            if pattern.search(text):
                return ScopeCheckResult(
                    allowed=False,
                    refusal_kind="forecast",
                    message=BLOCK_MESSAGES["forecast"],
                )

    if is_off_topic_deterministic(text):
        return ScopeCheckResult(
            allowed=False,
            refusal_kind="not_about_filings",
            message=BLOCK_MESSAGES["not_about_filings"],
        )

    return ScopeCheckResult(allowed=True)
