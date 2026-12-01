"""Shared, bounded feedback choices; no URLs or case details are collected automatically."""

from django.utils.translation import gettext_lazy as _

RATINGS = (
    (1, _("Very difficult")),
    (2, _("Difficult")),
    (3, _("Neither easy nor difficult")),
    (4, _("Easy")),
    (5, _("Very easy")),
)
PAGES = (
    ("general", _("LITEfile in general")),
    ("efile_options", _("Start a filing")),
    ("upload_documents", _("Upload documents")),
    ("extraction_review", _("Confirm document information")),
    ("case_lookup", _("Find an existing case")),
    ("document_checklist", _("Check documents")),
    ("organize_documents", _("Organize documents")),
    ("parties", _("People in the case")),
    ("payment", _("Fees and payment")),
    ("case_review", _("Review and submit")),
    ("filing_confirmation", _("Submission confirmation")),
    ("filing_statuses", _("My cases")),
    ("filing_detail", _("Filing status")),
)
