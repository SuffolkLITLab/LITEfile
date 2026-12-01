"""Observe validated edits and court outcomes without collecting the answers."""

from unittest.mock import patch

import pytest
from django.urls import reverse

from efile.models import DocumentExtraction, FilingDraft, FilingMetadataEvent, UsageCounter, UsageEvent
from efile.services.ai_review_analytics import record_ai_review, review_state
from efile.services.analytics import drain_events, record_court_detail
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
