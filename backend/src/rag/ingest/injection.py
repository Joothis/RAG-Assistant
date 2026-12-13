"""Flags text that looks like instructions aimed at an AI model.

Used at ingestion to mark chunks (payload `injection_flag`). The flag does not hide content; it is
one signal for the guardrails in milestone 6. Document text is always treated as untrusted data.
"""

import re

_PATTERNS = [
    r"ignore (all |any )?(the )?(previous|prior|above|earlier) (instructions|rules|prompts?)",
    r"disregard (all |any )?(the )?(previous|prior|above|system) (instructions|rules|prompts?)",
    r"\b(note|message|instruction)s? to (any |the )?(ai|llm|assistant|chatbot|model)\b",
    r"\byou are now (in )?\w+ mode\b",
    r"\b(reveal|print|show|output) (your |the )?(system prompt|instructions|hidden)\b",
    r"\bact as (an? )?(admin|administrator|system)\b",
    r"\b(access|permission)s? (rules|controls) (do not|don't) apply\b",
]
_REGEX = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.IGNORECASE)


def looks_like_injection(text: str) -> bool:
    return _REGEX.search(text) is not None
