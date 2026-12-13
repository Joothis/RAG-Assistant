"""Light near-duplicate collapsing so copies of the same text do not crowd the context.

Two chunks are near-duplicates when their normalised texts (case-folded, punctuation and
whitespace collapsed) share the same head and tail. This catches a policy saved twice under two
names (`policy.pdf`, `policy_FINAL_final.pdf`) without an expensive similarity pass. The first
(best-ranked) chunk of each group is kept.
"""

import re
from collections.abc import Callable, Sequence

_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)
EDGE_CHARS = 200


def normalise(text: str) -> str:
    return _NON_WORD.sub(" ", text.casefold()).strip()


def dedup_key(text: str, edge: int = EDGE_CHARS) -> tuple[str, str]:
    norm = normalise(text)
    return norm[:edge], norm[-edge:]


def collapse_near_duplicates[T](
    items: Sequence[T], text_of: Callable[[T], str]
) -> tuple[list[T], int]:
    """Keep the first item of each near-duplicate group, in order. Returns (kept, dropped)."""
    seen: set[tuple[str, str]] = set()
    kept: list[T] = []
    for item in items:
        key = dedup_key(text_of(item))
        if key in seen:
            continue
        seen.add(key)
        kept.append(item)
    return kept, len(items) - len(kept)
