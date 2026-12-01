"""Observe validated edits and court outcomes without collecting the answers."""

from unittest.mock import patch

import pytest
from django.urls import reverse

from efile.models import DocumentExtraction, FilingDraft, FilingMetadataEvent, FilingParty, UsageCounter, UsageEvent
from efile.services.ai_review_analytics import record_ai_review, review_state
from efile.services.analytics import drain_events, record_court_detail
from efile.services.people import claim_party_as_filer
from efile.tests.helpers import reviewed_document
from efile.workflow import WorkflowStepKey

pytestmark = pytest.mark.django_db


@pytest.fixture
def draft(client, django_user_model, settings):
    settings.DEBUG = False
    settings.LITEFILE_ANALYTICS_ENABLED = True
    user = django_user_model.objects.create_user(username="ai-review", tyler_jurisdiction="illinois")
    draft = FilingDraft.objects.create(
        user=user,
        jurisdiction="illinois",
        workflow_version=2,
        current_step=WorkflowStepKey.EXTRACTION_REVIEW,
        extracted_guesses={"plaintiff or petitioner names": "Alex Rivera"},
    )
    document = reviewed_document(draft=draft, role="lead", name="complaint.pdf")
    DocumentExtraction.objects.update_or_create(
        document=document,
        defaults={
            "status": "complete",
            "analysis_metadata": {"analysis_mode": "ai"},
            "classification": {
                "court": {"status": "selected", "route_key": "cook:cvd1"},
                "case type": {"status": "selected", "route_key": "NC"},
            },
            "evidence": {"filing phase": "initial"},
        },
    )
    client.force_login(user)
    session = client.session
    session["filing_draft_id"] = draft.pk
    session["auth_tokens"] = {"TYLER-TOKEN-ILLINOIS": "test-token"}
    session.save()
    return draft


def confirm(client, draft, **overrides):
    return client.post(
        reverse("extraction_review", args=["illinois"]) + f"?draft={draft.pk}",
        {
            "existing_case": "new",
            "court_code": "cook:cvd1",
            "case_category_code": "civil",
            "case_type_code": "NC",
            "party_id": [""],
            "party_name": ["Alexis Rivera"],
            "party_side": ["initiating"],
            **overrides,
        },
    )


def test_valid_confirmation_tracks_changes_and_outcome_without_names(client, draft):
    assert confirm(client, draft).status_code == 302
    draft.refresh_from_db()
    assert review_state(draft) == "changed"
    reviewed = UsageEvent.objects.filter(metric="ai_field_reviewed")
    assert {e.dimensions["ai_field"] for e in reviewed} == {"court", "case_type", "parties", "filing_phase"}
    assert UsageEvent.objects.get(metric="ai_field_changed").dimensions["ai_field"] == "parties"
    record_ai_review(draft)
    assert reviewed.count() == 4
    assert FilingMetadataEvent.objects.filter(kind="ai_review").count() == 1
    record_court_detail(draft, "filing-1", {"status": "rejected", "comments": [{"text": "Private clerk text"}]})
    assert UsageEvent.objects.get(metric="court_returned").dimensions["ai_review_state"] == "changed"
    assert UsageEvent.objects.get(metric="rejection_reason").dimensions["ai_review_state"] == "changed"
    collected = str(list(UsageEvent.objects.values("dimensions"))) + str(
        list(FilingMetadataEvent.objects.values("value"))
    )
    assert "Alex" not in collected and "Private clerk" not in collected
    drain_events()
    assert UsageCounter.objects.get(metric="ai_field_changed", dimension="ai_field").value == "parties"


def test_invalid_confirmation_does_not_record_and_unchanged_is_not_an_error(client, draft):
    assert confirm(client, draft, case_type_code="").status_code == 200
    assert not FilingMetadataEvent.objects.filter(kind="ai_review").exists()
    assert confirm(client, draft, party_name=["Alex Rivera"]).status_code == 302
    draft.refresh_from_db()
    assert review_state(draft) == "unchanged"
    assert not UsageEvent.objects.filter(metric="ai_field_changed").exists()


def test_new_source_does_not_inherit_review_and_non_ai_is_excluded(client, draft):
    confirm(client, draft)
    draft.refresh_from_db()
    extraction = DocumentExtraction.objects.get(document__draft=draft)
    extraction.save()
    assert review_state(draft) == "unreviewed"
    extraction.analysis_metadata = {"analysis_mode": "deterministic"}
    extraction.save()
    before = UsageEvent.objects.count()
    record_ai_review(draft)
    assert UsageEvent.objects.count() == before
    draft.ai_assistance_opted_out = True
    draft.save()
    assert review_state(draft) == "not_ai"


def test_existing_case_codes_are_not_user_edits_and_failure_does_not_block(draft):
    draft.existing_case = "existing"
    draft.previous_case_id = "court-id"
    draft.save()
    record_ai_review(draft)
    assert {e.dimensions["ai_field"] for e in UsageEvent.objects.filter(metric="ai_field_reviewed")} == {"filing_phase"}
    with patch("efile.services.ai_review_analytics.FilingMetadataEvent.objects.create", side_effect=RuntimeError):
        draft.existing_case = "new"
        draft.save()
        record_ai_review(draft)  # A broken analytics store cannot interrupt confirmation.


def test_filing_type_comparison_uses_the_saved_document_code(client, draft):
    extraction = DocumentExtraction.objects.get(document__draft=draft)
    extraction.classification["filing type"] = {"status": "selected", "route_key": "100"}
    extraction.save()
    for selected, state in [("100", "unchanged"), ("200", "changed"), ("100", "unchanged")]:
        assert confirm(client, draft, filing_type_code=selected, party_name=["Alex Rivera"]).status_code == 302
        draft.refresh_from_db()
        assert draft.documents.get(role="lead").filing_type_code == selected
        assert review_state(draft) == state
        if selected == "100" and not UsageEvent.objects.filter(metric="ai_field_changed").exists():
            assert not FilingMetadataEvent.objects.get(kind="ai_review").value["fields"]["filing_type"]
    assert UsageEvent.objects.filter(metric="ai_field_reviewed", dimensions__ai_field="filing_type").count() == 1
    assert UsageEvent.objects.filter(metric="ai_field_changed", dimensions__ai_field="filing_type").count() == 1
    assert [entry.value["fields"]["filing_type"] for entry in draft.metadata_events.filter(kind="ai_review")] == [
        False,
        True,
        False,
    ]


@pytest.mark.parametrize("rejected", [False, True])
def test_existing_case_proposals_count_both_acceptance_and_rejection(client, draft, rejected):
    draft.existing_case = "existing"
    draft.extracted_guesses = {"filing type": "Motion"}
    draft.save()
    extraction = DocumentExtraction.objects.get(document__draft=draft)
    extraction.evidence = {"filing phase": "subsequent"}
    extraction.save()
    for _ in range(2):
        assert (
            confirm(
                client, draft, existing_case="existing", reject_filing_proposal="yes" if rejected else ""
            ).status_code
            == 302
        )
    assert UsageEvent.objects.filter(metric="ai_field_reviewed", dimensions__ai_field="filing_type").count() == 1
    assert UsageEvent.objects.filter(metric="ai_field_changed", dimensions__ai_field="filing_type").count() == int(
        rejected
    )
    draft.refresh_from_db()
    assert review_state(draft) == ("changed" if rejected else "unchanged")


def test_replaced_source_does_not_inherit_a_proposal_rejection(client, draft):
    draft.existing_case = "existing"
    draft.extracted_guesses = {"filing type": "Old suggestion"}
    draft.save()
    extraction = DocumentExtraction.objects.get(document__draft=draft)
    extraction.evidence = {"filing phase": "subsequent"}
    extraction.save()
    assert confirm(client, draft, existing_case="existing", reject_filing_proposal="yes").status_code == 302
    draft.refresh_from_db()
    assert review_state(draft) == "changed"
    draft.documents.update(s3_key="replacement.pdf")
    draft.extracted_guesses = {"filing type": "New suggestion"}
    draft.save()
    assert confirm(client, draft, existing_case="existing").status_code == 302
    draft.refresh_from_db()
    assert draft.filing_type_proposal["rejected"]  # The old operational receipt can remain.
    assert review_state(draft) == "unchanged"
    assert UsageEvent.objects.filter(metric="ai_field_reviewed", dimensions__ai_field="filing_type").count() == 2
    assert UsageEvent.objects.filter(metric="ai_field_changed", dimensions__ai_field="filing_type").count() == 1
    record_court_detail(draft, "replacement-filing", {"status": "accepted"})
    assert UsageEvent.objects.get(metric="court_accepted").dimensions["ai_review_state"] == "unchanged"


def test_claimed_filer_remains_in_the_party_comparison_on_return(client, draft):
    filer = FilingParty.objects.create(draft=draft, role="filer", first_name="Alex", last_name="Rivera")
    assert confirm(client, draft, party_name=["Alex Rivera"]).status_code == 302
    draft.refresh_from_db()
    assert review_state(draft) == "unchanged"
    claim_party_as_filer(draft, draft.parties.get(role="other"))
    assert not draft.parties.filter(role="other").exists()
    # The confirmation form no longer offers a separate caption row for self.
    assert confirm(client, draft, party_id=[], party_name=[], party_side=[]).status_code == 302
    draft.refresh_from_db()
    assert review_state(draft) == "unchanged"
    assert not UsageEvent.objects.filter(metric="ai_field_changed").exists()
    # A genuine name correction still registers after the row was absorbed.
    filer.refresh_from_db()
    filer.first_name = "Alexis"
    filer.save()
    assert confirm(client, draft, party_id=[], party_name=[], party_side=[]).status_code == 302
    assert UsageEvent.objects.get(metric="ai_field_changed").dimensions["ai_field"] == "parties"


def test_filer_is_not_double_counted_before_caption_row_is_absorbed(client, draft):
    FilingParty.objects.create(
        draft=draft, role="filer", first_name="Alex", last_name="Rivera", party_side="initiating"
    )
    assert confirm(client, draft, party_name=["Alex Rivera"]).status_code == 302
    draft.refresh_from_db()
    assert review_state(draft) == "unchanged"


def test_confirmation_without_comparable_suggestions_is_unknown_not_unreviewed(client, draft):
    draft.extracted_guesses = {}
    draft.save()
    extraction = DocumentExtraction.objects.get(document__draft=draft)
    extraction.classification = {}
    extraction.evidence = {}
    extraction.save()
    assert review_state(draft) == "unreviewed"
    assert confirm(client, draft, party_id=[], party_name=[], party_side=[]).status_code == 302
    draft.refresh_from_db()
    assert review_state(draft) == "unknown"
    assert not UsageEvent.objects.filter(metric__in=["ai_field_reviewed", "ai_field_changed"]).exists()
