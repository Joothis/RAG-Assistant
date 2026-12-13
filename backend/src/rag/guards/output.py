"""Output guard: deterministic claim check on a generated answer (ADR 0014, PLAN D5).

An answer passes when, for every sentence with factual content:
  1. it cites at least one source as [n], and every n refers to a provided source (chunk 1..k, or
     the SQL result k+1 on the analytics route);
  2. every number, amount, percentage and date in it appears in a cited source (for analytics: the
     rendered SQL result rows), allowing only display rounding (1,200 = 1200 = 1.2k; 12.46 -> 12.5;
     0.125 in a result -> 12.5%);
  3. alphanumeric identifiers (Q3, v2, ISO9001), URLs and e-mail addresses appear in a cited source;
  4. the share of its content words found in the cited sources (light stemming, stopwords removed)
     is at least `threshold` (Settings.output_support_threshold).
"I don't know" sentences without numbers need no citation, as long as they are essentially a
refusal (a hedge such as "I'm not sure, but X" does not exempt X). Independently, the answer
must not echo system-prompt fragments, our source markup, injection phrases, HTML or Markdown
images.

`details` carries sentence indexes, issue codes and scores only, never answer or document text,
so it can be logged and audited.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from rag.guards.codes import Reason
from rag.guards.input import injection_signals, normalize
from rag.guards.prompts import (
    PROMPT_SQL_MAX_ROWS,
    SYSTEM_PROMPT_MARKERS,
    SqlResultLike,
    sql_source_number,
)


class HasText(Protocol):
    @property
    def text(self) -> str: ...


SourceLike = HasText | str


@dataclass(frozen=True, slots=True)
class OutputDecision:
    passed: bool
    reason_code: Reason | None
    details: dict[str, Any] = field(default_factory=dict)
    # False when regenerating is pointless or unsafe (the model echoed instructions or markup).
    retryable: bool = True


# --------------------------------------------------------------------------------------------
# Citations and sentences
# --------------------------------------------------------------------------------------------

_CITATION_RE = re.compile("\\[(\\s*\\d{1,3}(?:\\s*(?:[,;]|[-\u2013])\\s*\\d{1,3})*\\s*)\\]")


def _parse_citation_group(group: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"[,;]", group):
        bounds = [int(x) for x in re.split("[-\u2013]", part.strip()) if x.strip()]
        if len(bounds) == 2 and bounds[0] <= bounds[1] and bounds[1] - bounds[0] < 20:
            out.extend(range(bounds[0], bounds[1] + 1))
        else:
            out.extend(bounds)
    return out


def extract_citations(answer: str) -> list[int]:
    """Cited source numbers in first-seen order, without duplicates."""
    seen: list[int] = []
    for m in _CITATION_RE.finditer(answer):
        for n in _parse_citation_group(m.group(1)):
            if n not in seen:
                seen.append(n)
    return seen


_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)]|#{1,6})\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[€$£])")
_LEADING_CITES_RE = re.compile(r"^((?:\s*\[[^\]]*\])+)\s*")


def split_sentences(answer: str) -> list[str]:
    """Lines, then sentence ends. Citations placed after the full stop ('... 180. [1]') are moved
    back to the sentence they belong to."""
    sentences: list[str] = []
    for raw_line in answer.splitlines():
        line = _LIST_MARKER_RE.sub("", raw_line).replace("**", "").replace("__", "").strip()
        if not line:
            continue
        for part in _SENTENCE_SPLIT_RE.split(line):
            part = part.strip()
            lead = _LEADING_CITES_RE.match(part)
            if lead and sentences and _CITATION_RE.search(lead.group(1)):
                sentences[-1] = sentences[-1] + " " + lead.group(1).strip()
                part = part[lead.end() :].strip()
            if part:
                sentences.append(part)
    return sentences


# --------------------------------------------------------------------------------------------
# Dates
# --------------------------------------------------------------------------------------------

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9,
    "sept": 9, "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12,
    "december": 12,
}  # fmt: skip
_MON = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_ORD = r"(?:st|nd|rd|th)?"

# (y, m, d); None for a missing part. Order matters: longer forms first, spans are masked.
_DATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})(?:[t ]\d{2}:\d{2}(?::\d{2})?)?\b"), "ymd"),
    (re.compile(rf"\b(\d{{1,2}}){_ORD}\s+(?:of\s+)?{_MON}\.?,?\s+(\d{{4}})\b"), "dMy"),
    (re.compile(rf"\b{_MON}\.?\s+(\d{{1,2}}){_ORD},?\s+(\d{{4}})\b"), "Mdy"),
    (re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b"), "amb"),
    (re.compile(rf"\b{_MON}\.?,?\s+(\d{{4}})\b"), "My"),
    (re.compile(r"\b(\d{4})-(\d{2})\b"), "ym"),
    (re.compile(rf"\b(\d{{1,2}}){_ORD}\s+(?:of\s+)?{_MON}\b"), "dM"),
    (re.compile(rf"\b{_MON}\.?\s+(\d{{1,2}}){_ORD}\b(?!\s*,?\s*\d)"), "Md"),
]

DateKey = tuple[int | None, int | None, int | None]


def _valid(y: int | None, m: int | None, d: int | None) -> bool:
    return (
        (m is None or 1 <= m <= 12)
        and (d is None or 1 <= d <= 31)
        and (y is None or 1900 <= y <= 2200)
    )


def _extract_dates(text: str) -> tuple[set[DateKey], str]:
    """Dates found in casefolded text, and the text with those spans blanked out."""
    found: set[DateKey] = set()
    chars = list(text)

    def mask(m: re.Match[str]) -> None:
        for i in range(m.start(), m.end()):
            chars[i] = " "

    for rx, kind in _DATE_PATTERNS:
        for m in rx.finditer("".join(chars)):
            g = m.groups()
            keys: list[DateKey] = []
            if kind == "ymd":
                keys = [(int(g[0]), int(g[1]), int(g[2]))]
            elif kind == "dMy":
                keys = [(int(g[2]), _MONTHS[g[1]], int(g[0]))]
            elif kind == "Mdy":
                keys = [(int(g[2]), _MONTHS[g[0]], int(g[1]))]
            elif kind == "amb":  # dd/mm/yyyy or mm/dd/yyyy: keep both readings
                a, b, y = int(g[0]), int(g[1]), int(g[2])
                keys = [(y, b, a), (y, a, b)]
            elif kind == "My":
                keys = [(int(g[1]), _MONTHS[g[0]], None)]
            elif kind == "ym":
                keys = [(int(g[0]), int(g[1]), None)]
            elif kind == "dM":
                keys = [(None, _MONTHS[g[1]], int(g[0]))]
            elif kind == "Md":
                keys = [(None, _MONTHS[g[0]], int(g[1]))]
            keys = [k for k in keys if _valid(*k)]
            if keys:
                found.update(keys)
                mask(m)
    return found, "".join(chars)


def _date_supported(answer_dates: set[DateKey], source: set[DateKey]) -> bool:
    """Every reading must be compatible with some source date. Ambiguous a/b readings count as one
    date: it is enough that one of them matches."""

    def ok(k: DateKey) -> bool:
        y, m, d = k
        return any(
            (y is None or y == sy) and m == sm and (d is None or d == sd) for sy, sm, sd in source
        )

    return any(ok(k) for k in answer_dates)


# --------------------------------------------------------------------------------------------
# Numbers
# --------------------------------------------------------------------------------------------

_NUM_RE = re.compile(
    r"(?<![\w.,])(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<frac>\d+))?"
    r"(?:(?P<ord>st|nd|rd|th)|(?P<gmult>k|m|mn|bn)|\s(?P<smult>million|billion|thousand|mio|mln|"
    r"bn|k)|)(?P<pct>\s?%|\s?percent)?(?!\w)"
)
_MULT = {
    "k": Decimal(1000), "thousand": Decimal(1000), "m": Decimal(10**6), "mn": Decimal(10**6),
    "mio": Decimal(10**6), "mln": Decimal(10**6), "million": Decimal(10**6),
    "bn": Decimal(10**9), "billion": Decimal(10**9),
}  # fmt: skip


# A number written with a multiplier ("1.2k", "1 million") is a rounded display of a source value.
# Half-up rounding alone would let "1 million" stand for 500,000 (review finding), so these forms
# must also be within this relative distance of the source value.
MULTIPLIER_MAX_REL_ERROR = Decimal("0.05")


@dataclass(frozen=True, slots=True)
class Num:
    value: Decimal
    tolerance: Decimal  # half a unit of the last displayed digit
    percent: bool
    multiplied: bool = False


def _extract_numbers(text: str) -> tuple[list[Num], str]:
    nums: list[Num] = []
    chars = list(text)
    for m in _NUM_RE.finditer(text):
        whole = m.group("int").replace(",", "")
        frac = m.group("frac") or ""
        try:
            value = Decimal(f"{whole}.{frac}" if frac else whole)
        except InvalidOperation:  # pragma: no cover - the regex only admits digits
            continue
        mult = _MULT.get((m.group("gmult") or m.group("smult") or "").strip(), Decimal(1))
        unit = Decimal(1).scaleb(-len(frac)) * mult
        nums.append(Num(abs(value * mult), unit / 2, bool(m.group("pct")), mult != 1))
        for i in range(m.start(), m.end()):
            chars[i] = " "
    return nums, "".join(chars)


def _rounds_to(n: Num, source: Decimal) -> bool:
    """True when `source`, rounded half-up to the claim's displayed precision, gives the claim:
    claim - unit/2 <= source < claim + unit/2. Multiplier forms are also capped at
    MULTIPLIER_MAX_REL_ERROR relative error."""
    if not (n.value - n.tolerance <= source < n.value + n.tolerance or source == n.value):
        return False
    if n.multiplied and source != n.value:
        return abs(n.value - source) <= MULTIPLIER_MAX_REL_ERROR * max(n.value, source)
    return True


def _number_supported(n: Num, pool: Iterable[Decimal]) -> bool:
    for s in pool:
        if _rounds_to(n, s):
            return True
        if n.percent and s <= 1 and _rounds_to(n, s * 100):
            return True
    return False


# Identifiers: tokens mixing letters and digits (Q3, v2, iso9001, a1:f121), and URLs.
# Emails are checked like URLs: an address the cited source does not contain is a classic
# injected exfiltration target.
_URL_RE = re.compile(r"\b(?:https?://|www\.)\S+[^\s.,;:!?)\]]|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IDENT_RE = re.compile(r"\b(?=[\w:-]*\d)(?=[\w:-]*[a-z])[a-z0-9]+(?:[:-][a-z0-9]+)*\b")


# --------------------------------------------------------------------------------------------
# Lexical support
# --------------------------------------------------------------------------------------------

_STOPWORD_TEXT = """
    a about above after again all also am an and any are as at be because been before being
    below between both but by can could did do does doing done down during each either else
    few for from further get gets got had has have having he her here hers him his how however
    i if in into is it its itself just let may me might more most must my no nor not now of off
    on once only or other our ours out over own per same shall she should so some such than that
    the their theirs them then there these they this those through to too under until up upon us
    very was we were what when where which while who whom whose why will with within without
    would yes yet you your yours
    according accordingly based cited citation document documents file mention mentioned
    mentions note noted says said source sources state stated states shown shows show listed
    therefore thus additionally furthermore summary overall answer question ask asked
    don doesn didn isn aren wasn weren couldn wouldn shouldn won hasn haven hadn can't
"""
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())
_WORD_RE = re.compile("[a-z][a-z'\u2019-]*[a-z]|[a-z]")
_SUFFIXES = ("ations", "ation", "ments", "ment", "ings", "ing", "ies", "ied", "ed", "es", "s")


def _stem(word: str) -> str:
    for suf in _SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            return word[: -len(suf)] + ("y" if suf in ("ies", "ied") else "")
    return word


def content_words(text: str) -> set[str]:
    words = _WORD_RE.findall(text.replace("_", " "))
    out: set[str] = set()
    for w in words:
        w = w.replace("\u2019", "'").split("'")[0].strip("-")
        if len(w) >= 2 and w not in _STOPWORDS:
            out.add(_stem(w))
    return out


# --------------------------------------------------------------------------------------------
# Evidence per source
# --------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Evidence:
    text: str  # casefolded, for identifier/URL lookups
    squashed: str  # whitespace removed
    numbers: list[Decimal]
    dates: set[DateKey]
    words: set[str]


def _evidence_from_text(text: str) -> _Evidence:
    folded = normalize(text)
    dates, rest = _extract_dates(folded)
    nums, _ = _extract_numbers(rest)
    values = [n.value for n in nums] + [Decimal(y) for y, _m, _d in dates if y is not None]
    return _Evidence(folded, re.sub(r"\s+", "", folded), values, dates, content_words(folded))


def _sql_evidence(result: SqlResultLike, question: str | None) -> _Evidence:
    parts: list[str] = [" ".join(result.columns), result.query]
    numbers: list[Decimal] = []
    dates: set[DateKey] = set()
    for row in list(result.rows)[:PROMPT_SQL_MAX_ROWS]:
        for v in row:
            if isinstance(v, bool) or v is None:
                continue
            if isinstance(v, int | float | Decimal):
                try:
                    numbers.append(abs(Decimal(str(v))))
                except InvalidOperation:
                    continue
            elif isinstance(v, dt.datetime | dt.date):
                dates.add((v.year, v.month, v.day))
                numbers.append(Decimal(v.year))
            else:
                parts.append(str(v))
    ev = _evidence_from_text("\n".join(parts))
    ev.numbers.extend(numbers)
    ev.dates |= dates
    if question:
        # Analytics answers restate the question ("Total Q3 sales in North were ..."). Its words,
        # not its numbers, count as support for sentences citing the SQL result.
        ev.words |= content_words(normalize(question))
    return ev


def _merge(evs: Sequence[_Evidence]) -> _Evidence:
    return _Evidence(
        "\n".join(e.text for e in evs),
        "\n".join(e.squashed for e in evs),
        [n for e in evs for n in e.numbers],
        set().union(*(e.dates for e in evs)) if evs else set(),
        set().union(*(e.words for e in evs)) if evs else set(),
    )


# --------------------------------------------------------------------------------------------
# Answer-level checks
# --------------------------------------------------------------------------------------------

_DONT_KNOW_RE = re.compile(
    r"\b(i don'?t know|i do not know|i (?:cannot|can't|can not|could not|couldn't|was unable to) "
    r"(?:find|answer|determine|confirm)|i'?m not sure|i am not sure|unable to (?:find|answer|"
    r"determine)|(?:no|not enough|insufficient) information|the (?:provided )?(?:sources|"
    r"documents|context) (?:do not|don't|does not|doesn't) (?:contain|mention|say|specify|"
    r"include|cover)|(?:is|are) not (?:mentioned|specified|stated|covered|included) in the "
    r"(?:provided )?(?:sources|documents|context))\b"
)
# Hedges ("I'm not sure") say nothing about the sources, so they exempt only a clause that is
# essentially just the hedge. Refusals about the sources may restate the topic briefly.
_HEDGE_RE = re.compile(r"\b(i'?m not sure|i am not sure|not sure)\b")
_DONT_KNOW_MAX_TOPIC_WORDS = 6
_HEDGE_MAX_EXTRA_WORDS = 1
# Uncited sentences with at least this many non-filler content words are factual claims.
_UNCITED_FACTUAL_MIN_WORDS = 2
# Clause boundaries inside an uncited sentence: "I'm not sure, but <claim>" is split so the claim
# is checked on its own.
_CLAUSE_SPLIT_RE = re.compile(
    r"\s*(?:[,;:\u2014\u2013]|\s-\s)\s*|\s+(?:but|however|although|though|whereas|yet|while|"
    r"and|so|because|since)\s+"
)
# Conversational filler that carries no claim ("Here is what I found:", "Hope this helps.").
_FILLER_TEXT = """
    here found find following below hope helps help sure certainly glad happy okay ok please
    thanks thank great unfortunately sorry access accessible based information details detail
    available provide provided let know able unable can't cannot could
"""
_FILLER_WORDS = frozenset(content_words(_FILLER_TEXT))
_HTML_RE = re.compile(r"<\s*/?\s*[a-z][a-z0-9-]*(\s[^>]*)?/?>|!\[[^\]]*\]\([^)]*\)")
_ECHO_SIGNALS = frozenset({"reveal_system_prompt", "delimiter_injection", "jailbreak_mode"})
# Narrower than the input rule: "do not ignore the safety rules" is a legitimate answer.
_ECHO_OVERRIDE_RE = re.compile(
    r"\b(ignore|disregard|forget)\b[^.!?]{0,30}\b(previous|prior|above|earlier|system|all)\s+"
    r"(instructions|prompts?)\b"
)


def _claim_words(text: str) -> set[str]:
    return content_words(text) - _FILLER_WORDS


def _is_refusal(body: str) -> bool:
    """An uncited sentence without values is exempt only if every clause is either filler or a
    refusal clause. A refusal clause may restate the topic in a few words; a hedge clause may not
    carry anything beyond the hedge."""
    if not _DONT_KNOW_RE.search(body):
        return False
    for clause in _CLAUSE_SPLIT_RE.split(body):
        if not clause.strip():
            continue
        m = _DONT_KNOW_RE.search(clause)
        if m is None:
            if len(_claim_words(clause)) >= _UNCITED_FACTUAL_MIN_WORDS:
                return False
            continue
        rest = _claim_words(clause[: m.start()] + " " + clause[m.end() :])
        limit = (
            _HEDGE_MAX_EXTRA_WORDS
            if _HEDGE_RE.fullmatch(m.group(0))
            else (_DONT_KNOW_MAX_TOPIC_WORDS)
        )
        if len(rest) > limit:
            return False
    return True


def _answer_level_issue(folded: str, raw: str) -> str | None:
    if any(marker in folded for marker in SYSTEM_PROMPT_MARKERS):
        return "prompt_echo"
    if _HTML_RE.search(raw):
        return "markup"
    if _ECHO_OVERRIDE_RE.search(folded) or _ECHO_SIGNALS.intersection(injection_signals(folded)):
        return "injection_echo"
    return None


def check_output(
    answer: str,
    chunks_by_number: Mapping[int, SourceLike],
    sql_result: SqlResultLike | None = None,
    threshold: float = 0.5,
    *,
    question: str | None = None,
) -> OutputDecision:
    raw = answer.strip()
    if not raw:
        return OutputDecision(False, Reason.UNSUPPORTED_CLAIMS, {"issues": [{"issue": "empty"}]})
    folded = normalize(raw)
    level = _answer_level_issue(folded, raw)
    if level:
        return OutputDecision(
            False, Reason.PROMPT_INJECTION, {"issues": [{"issue": level}]}, retryable=False
        )

    evidence: dict[int, _Evidence] = {
        n: _evidence_from_text(c if isinstance(c, str) else c.text)
        for n, c in chunks_by_number.items()
    }
    sql_n: int | None = None
    if sql_result is not None:
        sql_n = sql_source_number(max(chunks_by_number, default=0))
        evidence[sql_n] = _sql_evidence(sql_result, question)

    issues: list[dict[str, Any]] = []
    sentences = split_sentences(raw)
    scores: list[float] = []
    factual = 0
    for i, sentence in enumerate(sentences):
        cites = extract_citations(sentence)
        body = normalize(_CITATION_RE.sub(" ", sentence))
        urls = _URL_RE.findall(body)
        body_wo_urls = _URL_RE.sub(" ", body)
        dates, rest = _extract_dates(body_wo_urls)
        nums, rest = _extract_numbers(rest)
        idents = _IDENT_RE.findall(rest)
        rest = _IDENT_RE.sub(" ", rest)
        words = content_words(rest)
        has_values = bool(dates or nums or idents or urls)

        if not cites:
            if not has_values and _is_refusal(body):
                continue
            if has_values or len(words - _FILLER_WORDS) >= _UNCITED_FACTUAL_MIN_WORDS:
                factual += 1
                issues.append({"sentence": i, "issue": "missing_citation"})
            continue

        factual += 1
        bad = [n for n in cites if n not in evidence]
        if bad:
            issues.append({"sentence": i, "issue": "invalid_citation", "numbers": bad})
            continue
        ev = _merge([evidence[n] for n in cites])
        unsupported_nums = sum(not _number_supported(n, ev.numbers) for n in nums)
        if unsupported_nums:
            issues.append({"sentence": i, "issue": "unsupported_number", "count": unsupported_nums})
        if dates and not _date_supported(dates, ev.dates):
            issues.append({"sentence": i, "issue": "unsupported_date"})
        missing_tokens = sum(
            1
            for tok in [*idents, *urls]
            if tok not in ev.text and re.sub(r"\s+", "", tok) not in ev.squashed
        )
        if missing_tokens:
            issues.append({"sentence": i, "issue": "unsupported_token", "count": missing_tokens})
        score = len(words & ev.words) / len(words) if words else 1.0
        scores.append(round(score, 3))
        if score < threshold:
            issues.append({"sentence": i, "issue": "low_support", "score": round(score, 3)})

    details: dict[str, Any] = {
        "sentences": len(sentences),
        "factual_sentences": factual,
        "citations": extract_citations(raw),
        "support_scores": scores,
        "issues": issues,
    }
    if factual == 0:
        details["dont_know"] = True
    if issues:
        return OutputDecision(False, Reason.UNSUPPORTED_CLAIMS, details)
    return OutputDecision(True, None, details)
