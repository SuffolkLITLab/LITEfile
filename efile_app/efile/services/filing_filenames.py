"""Names sent to Tyler, independent of draft labels and storage keys."""

import re
import unicodedata
from pathlib import Path

# TylerCodesParser.vetFileName checks Java String.length() after the proxy
# appends a lowercase .pdf. This limit applies even without a court regex.
MAX_FILENAME_UNITS = 50
# Leave room for a filer to add a short qualifier such as "Exhibit B".
_SUGGESTED_STEM_UNITS = 36
_COMPLETION_STAMP = re.compile(
    r"(?:[ _-]+(?i:completed)|(?<=[a-z])Completed)[ _-]*[0-9]{1,2}[.-][0-9]{1,2}[.-][0-9]{4}$"
)
_EXPORT_PREFIX = re.compile(r"^(?:microsoft word +[-–—] +|copy of +|(?:19|20)[0-9]{6}[ -][0-9]{6}[ -]+)", re.I)
# Only a separated "(1)" looks like a duplicate. Preserve citations like 12(b)(6).
_EXPORT_SUFFIX = re.compile(r"(?:[ -]+(?:final|v[0-9]+|print[ -]ready)| \([1-9][0-9]{0,2}\))$", re.I)
_SCANNER_NAME = re.compile(r"(?:scan(?:ned)?(?: document)?|img|image|document)[ .()0-9-]+", re.I)
_TRAILING_CONNECTORS = re.compile(r"(?: (?:a|an|and|for|in|of|or|the|to))+$", re.I)
_LABELED_ENDING = re.compile(
    r"\b(?:exhibit|attachment|part)[ -](?:[a-z0-9]{1,6}|\([0-9]{1,6}\))$"
    r"|\b(?:rule |section )?[0-9][0-9.-]{0,10}(?: ?\([a-z0-9]{1,4}\)){1,4}$",
    re.I,
)
_IDENTIFIER_ENDING = re.compile(
    r"\b(?:proposed order|signed order|proof of service|amended|proposed|signed)$"
    r"|(?<![0-9])\(?[0-9]{1,12}(?:[.-][0-9]{1,4}){0,2}\)?$",
    re.I,
)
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
    head = _title_prefix(stem, head_budget)
    return "-".join(filter(None, (head, tail))) or "Document"


def _title_prefix(stem, budget):
    if _units(stem) <= budget:
        return stem
    head = stem.encode("utf-16-le")[: budget * 2].decode("utf-16-le", errors="ignore")
    # Prefer whole words without losing most of a long, unbroken title.
    if stem[len(head)] not in " _-":
        breaks = list(_WORD_BREAK.finditer(stem, len(head) // 2, len(head) + 1))
        if breaks:
            head = head[: breaks[-1].start()]
    return head.rstrip(" ._-")


def _upload_title(name, document, lead_title):
    """Remove stacked export markers only at the edges of an overlong upload."""
    stem = name[:-4] if name.lower().endswith(".pdf") else name
    title = " ".join(stem.replace("_", " ").split())
    while title:
        shorter = _EXPORT_PREFIX.sub("", title)
        if not _LABELED_ENDING.search(shorter):
            shorter = _EXPORT_SUFFIX.sub("", shorter)
        shorter = _COMPLETION_STAMP.sub("", shorter).strip(" -")
        if not shorter or shorter == title:
            break
        title = shorter

    # A generic scan has no meaningful words to keep. An attachment can
    # share its parent's filing code, so never infer its title from that code.
    if _SCANNER_NAME.fullmatch(title) and not document.attached_to_id:
        filing_type = document.filing_type_name.strip()
        if document.filing_type_code and filing_type.casefold() not in {"", "other", "initial filing", "miscellaneous"}:
            return filing_type
        if document.role == "lead" and isinstance(lead_title, str) and lead_title.strip():
            return lead_title.strip()
    return title


def _suggested_stem(title, budget):
    # Keep a complete title when the cleanup alone was enough.
    if _units(title) <= budget:
        return title or "Document"
    ending = _LABELED_ENDING.search(title) or _IDENTIFIER_ENDING.search(title)
    tail = ending.group() if ending and _units(ending.group()) < budget else ""
    prefix = _title_prefix(title, min(_SUGGESTED_STEM_UNITS, budget - _units(tail) - 1))
    return "-".join(filter(None, (_TRAILING_CONNECTORS.sub("", prefix), tail))) or "Document"


def filing_filename(name, used, *, suggest=False):
    """Allocate a stable PDF name in draft order, including any collision suffix."""
    stem = unicodedata.normalize("NFC", name).replace("\\", "-").replace("/", "-")
    stem = "".join(c if c.isprintable() else " " for c in stem).strip().rstrip(" .")
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    stem = stem.strip(" ._-") or "Document"
    shorten = _suggested_stem if suggest else _shorten
    number = 1
    while True:
        suffix = ".pdf" if number == 1 else f"-{number}.pdf"
        filename = shorten(stem, MAX_FILENAME_UNITS - len(suffix)) + suffix
        if filename.casefold() not in used:
            used.add(filename.casefold())
            return filename
        number += 1


def suggest_document_names(documents, *, lead_title=""):
    """Prefill Organize only for long upload defaults, preserving saved edits and handoff titles."""
    used = set()
    candidates = []
    for document in documents:
        original = document.original_filename
        if original and document.preparation.startswith("converted"):
            original = Path(original).stem + ".pdf"
        name = document.name or original
        if not document.document_type_confirmed and name == original and _units(name) > MAX_FILENAME_UNITS:
            candidates.append((document, name))
        else:
            # Reserve existing names first, even when a short file comes last.
            filing_filename(name, used)

    for document, name in candidates:
        title = _upload_title(name, document, lead_title)
        document.suggested_filename = filing_filename(title, used, suggest=True)
