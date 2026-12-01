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
    ("filing_path", _("Choose a filing path")),
    ("preview_documents", _("Preview documents")),
    ("case_confirmation", _("Confirm an existing case")),
    ("case_filing_types", _("Choose filing types")),
    ("your_information", _("Your information")),
    ("party_details", _("Party details")),
    ("case_questions", _("Court questions")),
    ("service", _("Service contacts")),
    ("waiver_documents", _("Fee waiver documents")),
    ("my_drafts", _("My drafts")),
    ("filing_plans", _("Filing plans")),
    ("find_documents", _("Find documents")),
    ("jurisdiction_about", _("About LITEfile")),
    ("jurisdiction_terms_of_service", _("Terms and privacy")),
    ("parties", _("People in the case")),
    ("payment", _("Fees and payment")),
    ("case_review", _("Review and submit")),
    ("filing_confirmation", _("Submission confirmation")),
    ("filing_statuses", _("My cases")),
    ("filing_detail", _("Filing status")),
)
