"""Expanded reporting preserves code selections without retaining personal data."""

import pytest

from efile.models import FilingDocument, FilingDraft, FilingParty, UsageCounter, UsageEvent
from efile.services.analytics import drain_events, record_court_detail, record_event, record_transmission_details
from efile.services.people import claim_party_as_filer

pytestmark = pytest.mark.django_db


@pytest.fixture
def draft(django_user_model, settings):
    settings.DEBUG = False
    settings.LITEFILE_ANALYTICS_ENABLED = True
    user = django_user_model.objects.create_user(username="report-filer")
    return FilingDraft.objects.create(
        user=user,
        jurisdiction="illinois",
        existing_case="new",
        court_code="cook:law1",
        case_category_code="7",
        case_type_code="42",
        selected_payment_account_type="waiver",
    )


def test_selection_codes_and_opt_out_survive_only_as_marginal_counts(draft):
    FilingParty.objects.create(draft=draft, role="filer", party_type="P", first_name="Private person")
    draft.ai_assistance_opted_out = True
    draft.save()
    record_event(draft, "review")
    record_event(draft, "review")
    record_event(draft, "ai_opted_out")
    event = UsageEvent.objects.get(metric="review")
    assert event.dimensions["case_category_code"] == "7"
    assert event.dimensions["case_type_code"] == "42"
    assert event.dimensions["payment_account_type"] == "waiver"
    assert event.dimensions["party_role"] == "P"
    assert event.dimensions["ai_assistance"] == "opted_out"
    assert UsageEvent.objects.filter(metric="ai_opted_out").count() == 1
    assert "Private person" not in str(event.dimensions)
    record_court_detail(draft, "filing-1", {"status": "rejected", "comments": []})
    assert UsageEvent.objects.get(metric="court_returned").dimensions["ai_assistance"] == "opted_out"
    drain_events()
    assert all(event.dimensions == {} for event in UsageEvent.objects.all())
    assert UsageCounter.objects.get(metric="review", dimension="case_type_code").count == 1


def test_each_document_uses_its_own_filing_code(draft):
    FilingDocument.objects.create(draft=draft, role="lead", filing_type_code="100")
    FilingDocument.objects.create(draft=draft, role="supporting", filing_type_code="200")
    record_transmission_details(draft)
    record_transmission_details(draft)
    events = UsageEvent.objects.filter(metric="document_filing_transmitted")
    assert events.count() == 2
    assert {event.dimensions["filing_type"] for event in events} == {"100", "200"}
    assert {event.dimensions["document_role"] for event in events} == {"lead", "supporting"}
    drain_events()
    assert UsageCounter.objects.get(metric="document_filing_transmitted", granularity="day").count == 2


@pytest.mark.parametrize("source", ["court", "added"])
def test_existing_case_role_follows_the_linked_roster_party(draft, source):
    draft.existing_case = "existing"
    draft.save()
    filer = FilingParty.objects.create(draft=draft, role="filer", party_type="old-role")
    party = FilingParty.objects.create(draft=draft, role="other", source=source, party_type="DEF")
    claim_party_as_filer(draft, party)
    filer.refresh_from_db()
    assert filer.party_type == ""  # The roster row now owns the court role.
    record_event(draft, "review")
    record_court_detail(draft, "filing-1", {"status": "accepted"})
    for metric in ("review", "court_accepted"):
        assert UsageEvent.objects.get(metric=metric).dimensions["party_role"] == "DEF"
    drain_events()
    assert UsageCounter.objects.get(metric="review", dimension="party_role").value == "DEF"


def test_bad_code_does_not_drop_other_metrics_and_excluded_users_do_not_count(draft):
    draft.case_type_code = "private@example.com"
    draft.save()
    record_event(draft, "review")
    assert UsageEvent.objects.get(metric="review").dimensions["case_type_code"] == "unknown"
    draft.user.analytics_excluded = True
    draft.user.save()
    record_event(draft, "submission_attempt")
    assert not UsageEvent.objects.filter(metric="submission_attempt").exists()
