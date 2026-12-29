"""The proxy counts UTF-16 units, including its required lowercase extension."""

from types import SimpleNamespace

import pytest

from efile.services.filing_filenames import filing_filename, suggest_document_names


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


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("JordanTaylorAnswerOrResponseCompleted12.29.2026.pdf", "JordanTaylorAnswerOrResponse.pdf"),
        ("Jordan_Taylor_Answer_or_Response_Completed12.29.2026.pdf", "Jordan Taylor Answer or Response.pdf"),
        ("Motion for a continuance of the initial hearing Exhibit A.pdf", "Motion for a continuance-Exhibit A.pdf"),
        (
            "Plaintiff's signed affidavit in support of motion 2026-12-29.pdf",
            "Plaintiff's signed affidavit-2026-12-29.pdf",
        ),
        (
            "Motion for leave to submit additional evidence in support of the petition.pdf",
            "Motion for leave to submit.pdf",
        ),
        ("😀" * 24 + ".pdf", "😀" * 18 + ".pdf"),
    ],
)
def test_short_upload_suggestions(name, expected):
    document = SimpleNamespace(
        document_type_confirmed=False, name=name, original_filename=name, preparation="unchanged"
    )
    suggest_document_names([document])
    assert document.suggested_filename == expected
    assert document.name == document.original_filename == name


def test_suggestions_preserve_edits_and_reserve_later_names():
    title = "Application for waiver of court fees"
    name = title + " completed 12.29.2026.pdf"
    converted = SimpleNamespace(
        document_type_confirmed=False, name="", original_filename=name[:-4] + ".docx", preparation="converted"
    )
    duplicate = SimpleNamespace(
        document_type_confirmed=False, name=name, original_filename=name, preparation="flattened"
    )
    short = SimpleNamespace(
        document_type_confirmed=False, name=title + ".pdf", original_filename=title + ".pdf", preparation="unchanged"
    )
    edited = SimpleNamespace(
        document_type_confirmed=False, name=name, original_filename="form.pdf", preparation="unchanged"
    )
    exact = SimpleNamespace(
        document_type_confirmed=False,
        name="a" * 46 + ".pdf",
        original_filename="a" * 46 + ".pdf",
        preparation="unchanged",
    )
    suggest_document_names([converted, duplicate, short, edited, exact])
    assert converted.suggested_filename == title + "-2.pdf"
    assert duplicate.suggested_filename == title + "-3.pdf"
    for document in (short, edited, exact):
        assert not hasattr(document, "suggested_filename")


@pytest.mark.parametrize(
    "label", ["Exhibit-A", "Exhibit AA", "Exhibit (1)", "Attachment 12B", "Part II", "Proposed Order", "001234"]
)
def test_suggestion_keeps_identifying_suffix(label):
    name = f"Defendant's motion to dismiss for lack of jurisdiction {label}.pdf"
    document = SimpleNamespace(
        document_type_confirmed=False, name=name, original_filename=name, preparation="unchanged"
    )
    suggest_document_names([document])
    assert document.suggested_filename.endswith(label + ".pdf")
    assert len(document.suggested_filename) <= 50


def test_repeated_separators_cannot_exhaust_suggestion_budget():
    name = "Motion_Exhibit" + "-" * 60 + "A.pdf"
    used = set()
    for _ in range(12):
        suggestion = filing_filename(name, used, suggest=True)
        assert len(suggestion.encode("utf-16-le")) <= 100


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Microsoft Word - Amended Motion for Temporary Relief.pdf", "Amended Motion for Temporary Relief.pdf"),
        (
            "Copy of Signed Financial Affidavit of Jordan Taylor (1).pdf",
            "Signed Financial Affidavit of Jordan Taylor.pdf",
        ),
        ("20261229_143022_Proposed_Order_for_Temporary_Relief.pdf", "Proposed Order for Temporary Relief.pdf"),
        ("Amended_Answer_and_Counterclaim_FINAL_v3_PRINT_READY.pdf", "Amended Answer and Counterclaim.pdf"),
        ("Copy of Microsoft Word - Final Judgment Signed_v2_PRINT_READY (2).pdf", "Final Judgment Signed.pdf"),
        ("Copy of Motion for Final Judgment Exhibit 12B_FINAL_v3.pdf", "Motion for Final Judgment Exhibit 12B.pdf"),
        ("Copy of Petition for Review 2026-12-29_PRINT_READY.pdf", "Petition for Review 2026-12-29.pdf"),
    ],
)
def test_clean_long_export_names(name, expected):
    assert len(name) > 50
    doc = SimpleNamespace(document_type_confirmed=False, name=name, original_filename=name, preparation="unchanged")
    suggest_document_names([doc])
    assert doc.suggested_filename == expected
    assert doc.name == doc.original_filename == name


@pytest.mark.parametrize(
    "name",
    [
        "Microsoft Word - Motion to Dismiss.pdf",
        "Copy of Financial Affidavit (1).pdf",
        "20261229_143022_Summons.pdf",
        "Answer_FINAL_v3_PRINT_READY.pdf",
        "Scan_20261229_001.pdf",
        "Copy of " + "a" * 38 + ".pdf",
    ],
)
def test_export_markers_on_names_that_fit_are_untouched(name):
    assert len(name) <= 50
    doc = SimpleNamespace(document_type_confirmed=False, name=name, original_filename=name, preparation="unchanged")
    suggest_document_names([doc], lead_title="Motion")
    assert not hasattr(doc, "suggested_filename")


@pytest.mark.parametrize(
    ("role", "parent", "filing_type", "expected"),
    [
        ("lead", None, "Affidavit", "Affidavit.pdf"),
        ("lead", None, "", "Motion for Relief.pdf"),
        ("lead", None, "Initial Filing", "Motion for Relief.pdf"),
        ("supporting", None, "Affidavit", "Affidavit.pdf"),
        ("supporting", None, "", None),
        ("supporting", 1, "Affidavit", None),
    ],
)
def test_long_scans_use_only_their_own_title(role, parent, filing_type, expected):
    name = "Scan_20261229_143022_00000000000000000000000000000001.pdf"
    doc = SimpleNamespace(
        name=name,
        original_filename=name,
        preparation="unchanged",
        document_type_confirmed=False,
        role=role,
        attached_to_id=parent,
        filing_type_code="A" if filing_type else "",
        filing_type_name=filing_type,
    )
    suggest_document_names([doc], lead_title="Motion for Relief")
    if expected:
        assert doc.suggested_filename == expected
    else:
        assert doc.suggested_filename.startswith("Scan ")
        assert len(doc.suggested_filename) <= 50


@pytest.mark.parametrize("citation", ["Rule 12(b)(6)", "Rule 12 (b) (6)", "Section 2-619(a)(9)"])
def test_citation_is_not_a_download_copy_number(citation):
    name = f"Defendant's Motion to Dismiss Pursuant to {citation}.pdf"
    doc = SimpleNamespace(document_type_confirmed=False, name=name, original_filename=name, preparation="unchanged")
    suggest_document_names([doc])
    assert doc.suggested_filename.endswith(citation + ".pdf")
    assert len(doc.suggested_filename) <= 50
