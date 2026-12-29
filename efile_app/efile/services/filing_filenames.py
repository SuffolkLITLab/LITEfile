"""Names sent to Tyler, independent of draft labels and storage keys."""

import re
import unicodedata

# TylerCodesParser.vetFileName checks Java String.length() after the proxy
# appends a lowercase .pdf. This limit applies even without a court regex.
MAX_FILENAME_UNITS = 50
# Also recognize run-together names such as AnswerOrResponseCompleted12.29.2026.
_WORD_BREAK = re.compile(r"[ _]|(?<![0-9])-|(?<=[a-z])(?=[A-Z0-9])")


def _units(value):
    return len(value.encode("utf-16-le")) // 2


def _shorten(stem, budget):
    if _units(stem) <= budget:
        return stem

    # Keep identifying endings like exhibit numbers or dates. Decode each
    # slice separately so a split surrogate pair never reaches the payload.
    encoded = stem.encode("utf-16-le")
    tail = encoded[-12 * 2 :].decode("utf-16-le", errors="ignore")
    tail_start = len(stem) - len(tail)
    if stem[tail_start - 1] not in " _-":
        boundary = _WORD_BREAK.search(stem, tail_start)
        if boundary:
            tail = stem[boundary.start() :]
        else:
            # Preserve a long final word like "Interrogatories" when it
            # still leaves at least half the budget for the title.
            last_word = re.split(r"[ _-]", stem)[-1]
            if _units(last_word) <= budget // 2:
                tail = last_word
    tail = tail.lstrip(" ._-")
    head_budget = budget - (1 if tail else 0) - _units(tail)
    head = encoded[: head_budget * 2].decode("utf-16-le", errors="ignore")
    # Prefer whole words without losing most of a long, unbroken title.
    if stem[len(head)] not in " _-":
        breaks = list(_WORD_BREAK.finditer(stem, len(head) // 2, len(head) + 1))
        if breaks:
            head = head[: breaks[-1].start()]
    return "-".join(filter(None, (head.rstrip(" ._-"), tail))) or "Document"


def filing_filename(name, used):
    """Allocate a stable PDF name in draft order, including any collision suffix."""
    stem = unicodedata.normalize("NFC", name).replace("\\", "-").replace("/", "-")
    stem = "".join(c if c.isprintable() else " " for c in stem).strip().rstrip(" .")
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    stem = stem.strip(" ._-") or "Document"
    number = 1
    while True:
        suffix = ".pdf" if number == 1 else f"-{number}.pdf"
        filename = _shorten(stem, MAX_FILENAME_UNITS - len(suffix)) + suffix
        if filename.casefold() not in used:
            used.add(filename.casefold())
            return filename
        number += 1
