"""Bounded observations of edits to AI-assisted suggestions, never their values."""

import hashlib
import logging

from django.db import transaction

from efile.models import DocumentExtraction, FilingDocument, FilingMetadataEvent
from efile.party_sides import PartySide, side_for_party_type_name
from efile.services.extracted_parties import extracted_party_suggestions, party_display_name
from efile.services.extraction_confirmation import extraction_review_fingerprint
from efile.services.filing_type_proposals import current_proposal
from efile.workflow import ExistingCase

logger = logging.getLogger(__name__)
AI_FIELDS = frozenset(
    {"court", "case_category", "case_type", "filing_type", "filing_phase", "docket_number", "parties"}
)
AI_REVIEW_STATES = frozenset({"changed", "unchanged", "unreviewed", "not_ai", "unknown"})


def _ai_extraction(draft):
    if draft.ai_assistance_opted_out:
        return None
    return (
        DocumentExtraction.objects.select_related("document")
        .filter(
            document__draft=draft,
            document__role=FilingDocument.Role.LEAD,
            status=DocumentExtraction.Status.COMPLETE,
            analysis_metadata__analysis_mode="ai",
        )
        .first()
    )


def _normalized(value):
    return " ".join(str(value or "").split()).casefold()


def reviewed_fields(draft, extraction):
    """Compare only fields the confirmation screen lets the filer decide."""
    changes = {}
    if draft.existing_case == ExistingCase.NEW:
        for level, attribute in (
            ("court", "court_code"),
            ("case category", "case_category_code"),
            ("case type", "case_type_code"),
            ("filing type", "filing_type_code"),
        ):
            selected = (extraction.classification or {}).get(level, {})
            if selected.get("status") == "selected" and selected.get("route_key"):
                # Saving a document syncs its code through a separate draft
                # instance. The view's draft can still hold the previous code.
                actual_value = (
                    extraction.document.filing_type_code if level == "filing type" else getattr(draft, attribute)
                )
                changes[level.replace(" ", "_")] = str(selected["route_key"]) != str(actual_value)
        suggested = [
            (_normalized(row["name"]), row["side"])
            for row in extracted_party_suggestions(draft.extracted_guesses)
            if row["side"] in {PartySide.INITIATING, PartySide.RESPONDING}
        ]
        if suggested:
            actual = [
                (_normalized(party_display_name(party)), party.party_side)
                for party in draft.parties.filter(role="other")
            ]
            # "That party is me" folds a caption row into the account's filer
            # row. Include it on a return visit without counting it twice if
            # the caption row has not yet been absorbed.
            filer = draft.parties.filter(role="filer").first()
            if filer:
                side = filer.party_side or side_for_party_type_name(filer.party_type_name)
                name = _normalized(party_display_name(filer))
                if name and side in {PartySide.INITIATING, PartySide.RESPONDING} and (name, side) not in actual:
                    actual.append((name, side))
            changes["parties"] = sorted(suggested) != sorted(actual)
    else:
        # Court lookup owns an existing case's classification. Do not count
        # its codes as user corrections of the AI classification.
        proposal = current_proposal(draft)
        if proposal and proposal.get("source") == "ai" and proposal.get("name"):
            changes["filing_type"] = bool(proposal.get("rejected"))
        # A confirmed court number is not an edit made on this screen.
        number = (draft.extracted_guesses or {}).get("docket number")
        if number and not draft.previous_case_id:
            changes["docket_number"] = _normalized(number) != _normalized(draft.docket_number)
    phase = {"initial": ExistingCase.NEW, "subsequent": ExistingCase.EXISTING}.get(
        (extraction.evidence or {}).get("filing phase")
    )
    if phase:
        changes["filing_phase"] = phase != draft.existing_case
    return changes


def review_state(draft):
    if draft.ai_assistance_opted_out:
        return "not_ai"
    extraction = _ai_extraction(draft)
    if extraction is None:
        return "unknown"
    fingerprint = extraction_review_fingerprint(draft)
    event = draft.metadata_events.filter(kind="ai_review", value__fingerprint=fingerprint).last()
    if event is None:
        return "unreviewed"
    state = event.value.get("state")
    return state if state in AI_REVIEW_STATES else "unknown"


def record_ai_review(draft):
    """Called only after successful confirmation; failures cannot block filing."""
    from efile.services.analytics import eligible, record_event

    try:
        if not eligible(draft):
            return
        extraction = _ai_extraction(draft)
        if extraction is None:
            return
        changes = reviewed_fields(draft, extraction)
        fingerprint = extraction_review_fingerprint(draft)
        value = {
            "fingerprint": fingerprint,
            "state": "changed" if any(changes.values()) else "unchanged" if changes else "unknown",
            "fields": changes,
        }
        with transaction.atomic():
            last = draft.metadata_events.filter(kind="ai_review").last()
            if last is None or last.value != value:
                FilingMetadataEvent.objects.create(draft=draft, path="ai_review", kind="ai_review", value=value)
            for field, changed in changes.items():
                operation = hashlib.sha256(f"{fingerprint}:{field}".encode()).hexdigest()
                record_event(draft, "ai_field_reviewed", operation=operation, extra_dimensions={"ai_field": field})
                if changed:
                    record_event(draft, "ai_field_changed", operation=operation, extra_dimensions={"ai_field": field})
    except Exception:
        logger.error("AI review usage could not be queued; collection is degraded")
