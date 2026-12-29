"""The proxy counts UTF-16 units, including its required lowercase extension."""

import pytest

from efile.services.filing_filenames import filing_filename


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Petition.pdf", "Petition.pdf"),
        (
            "SampleLastNameAnswerorResponseCompleted12.29.2026.pdf",
            "SampleLastNameAnswerorResponse-12.29.2026.pdf",
        ),
        ("A" * 46 + ".PDF", "A" * 46 + ".pdf"),
        ("Order.PdF .", "Order.pdf"),
        (
            "Plaintiffs Response to Defendants First Interrogatories.pdf",
            "Plaintiffs Response to-Interrogatories.pdf",
        ),
        (
            "plaintiffs-supplemental-motion-for-relief-exhibit-12.pdf",
            "plaintiffs-supplemental-motion-for-exhibit-12.pdf",
        ),
        ("Motion for relief from judgment filed on 2026-12-29.pdf", "Motion for relief from judgment-2026-12-29.pdf"),
        ("Motion 12/29/2026", "Motion 12-29-2026.pdf"),
        ("Motion\nfor relief.pdf", "Motion for relief.pdf"),
        ("", "Document.pdf"),
        (".pdf", "Document.pdf"),
        ("_" * 60, "Document.pdf"),
        ("😀" * 23 + ".pdf", "😀" * 23 + ".pdf"),
    ],
)
def test_pdf_names(name, expected):
    assert filing_filename(name, set()) == expected


@pytest.mark.parametrize(
    "stem",
    [
        "A" * 47,
        "A" * 32 + "😀" * 10 + "B" * 11,
        "SampleLastNameAnswerorResponseCompleted12.29.2026",
    ],
)
def test_long_names_and_numbered_duplicates_fit(stem):
    used = set()
    names = [filing_filename(stem + ".PDF", used) for _ in range(12)]
    assert len(set(names)) == 12
    assert names[0].startswith(stem[:10])
    assert names[0].endswith(stem[-10:] + ".pdf")
    assert names[-1].endswith("-12.pdf")
    assert all(len(name.encode("utf-16-le")) <= 100 for name in names)


def test_collision_with_existing_number_and_unicode_equivalent():
    used = set()
    assert filing_filename("Café-2.pdf", used) == "Café-2.pdf"
    assert filing_filename("Café.pdf", used) == "Café.pdf"
    assert filing_filename("cafe\u0301.PDF", used) == "café-3.pdf"
