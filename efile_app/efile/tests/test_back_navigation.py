from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from bs4 import BeautifulSoup
from django.conf import settings
from django.urls import reverse

from efile.models import FilingDocument, FilingDraft, FilingParty
from efile.services.current_drafts import CURRENT_DRAFT_SESSION_KEY
from efile.tests.helpers import reviewed_document
from efile.workflow import ExistingCase, WorkflowStepKey

PARTY_TYPES = [
    {"code": "PET", "name": "Petitioner", "address_required": False},
    {"code": "RESP", "name": "Respondent", "address_required": False},
]


@pytest.fixture(autouse=True)
def _stub_party_types(monkeypatch):
    monkeypatch.setattr("efile.services.people.get_party_types", lambda *args, **kwargs: PARTY_TYPES)
    monkeypatch.setattr("efile.views.parties.get_party_types", lambda *args, **kwargs: PARTY_TYPES)


def _back_href(response) -> str:
    soup = BeautifulSoup(response.content, "html.parser")
    for link in soup.select(".workflow-actions a"):
        text = link.get_text(" ", strip=True)
        if text.startswith("Back"):
            return str(link["href"])
    raise AssertionError("No Back link found in .workflow-actions")


def _setup_signed_in_draft(
    client,
    django_user_model,
    *,
    username="back_nav_user",
    existing_case=ExistingCase.NEW,
    supplemental_fields=None,
):
    user = django_user_model.objects.create_user(
        username=username, password="pw", email="filer@example.com", tyler_jurisdiction="illinois"
    )
    draft = FilingDraft.objects.create(
        user=user,
        jurisdiction="illinois",
        workflow_version=2,
        existing_case=existing_case,
        court_code="cook:law1",
        court_name="Cook County Law Division",
        case_category_code="civil",
        case_category_name="Civil",
        case_type_code="contract",
        case_type_name="Contract",
        previous_case_id="case-track-1" if existing_case == ExistingCase.EXISTING else "",
        docket_number="2026-L-0001" if existing_case == ExistingCase.EXISTING else "",
        case_title="Doe v. Roe" if existing_case == ExistingCase.EXISTING else "",
        existing_case_snapshot=(
            {
                "status": "loaded",
                "confirmed": True,
                "court": "cook:law1",
                "tracking_id": "case-track-1",
                "source_environment": settings.EFSP_URL,
                "parties": [],
            }
            if existing_case == ExistingCase.EXISTING
            else {}
        ),
        selected_payment_account_id="pay-1",
        selected_payment_account_name="Visa",
        supplemental_fields=supplemental_fields or {"_filing_path_source": "question"},
        current_step=WorkflowStepKey.REVIEW,
    )
    reviewed_document(
        draft=draft,
        role=FilingDocument.Role.LEAD,
        name="Complaint.pdf",
        original_filename="Complaint.pdf",
        s3_key="uploads/complaint.pdf",
        filing_type_code="COMP",
        filing_type_name="Complaint",
        document_type_code="PUB",
        document_type_name="Public",
        document_type_confirmed=True,
    )
    FilingParty.objects.create(
        draft=draft,
        role="filer",
        first_name="Jamie",
        last_name="Rivera",
        address_line_1="100 State Street",
        city="Chicago",
        state="IL",
        zip_code="60601",
        email="jamie@example.com",
        phone="312-555-0100",
        party_type="PET",
        party_type_name="Petitioner",
        is_filing_party=True,
    )
    client.force_login(user)
    session = client.session
    session[CURRENT_DRAFT_SESSION_KEY] = draft.pk
    session["jurisdiction"] = "illinois"
    session["auth_tokens"] = {"TYLER-TOKEN-ILLINOIS": "tok-123"}
    session.save()
    return draft


@pytest.mark.django_db
def test_new_case_back_buttons_walk_all_the_way_to_start(client, django_user_model):
    _setup_signed_in_draft(client, django_user_model, username="new_case_walker", existing_case=ExistingCase.NEW)

    expected_steps = [
        "case_review",
        "payment",
        "service",
        "parties",
        "organize_documents",
        "document_checklist",
        "extraction_review",
        "upload_documents",
        "filing_path",
        "efile_options",
    ]
    current_url = reverse(expected_steps[0], kwargs={"jurisdiction": "illinois"})

    with (
        patch("efile.views.parties.get_party_types", return_value=PARTY_TYPES),
        patch("efile.views.your_information.cached_account_profile", return_value=None),
        patch("efile.views.organize_documents.draft_unavailable_message", return_value=""),
        patch("efile.views.document_checklist.draft_unavailable_message", return_value=""),
        patch("efile.views.service_contacts.draft_unavailable_message", return_value=""),
        patch("efile.views.extraction_review.prepare_document_review", return_value=None),
    ):
        for index, step_name in enumerate(expected_steps[:-1]):
            response = client.get(current_url)
            assert response.status_code == 200, f"Step {step_name} returned {response.status_code}"
            next_back = _back_href(response)
            expected_next_path = reverse(expected_steps[index + 1], kwargs={"jurisdiction": "illinois"})
            assert urlsplit(next_back).path == expected_next_path
            current_url = next_back

        final_response = client.get(current_url)
        assert final_response.status_code == 200


@pytest.mark.django_db
def test_existing_case_back_buttons_walk_all_the_way_non_destructively(client, django_user_model):
    draft = _setup_signed_in_draft(
        client, django_user_model, username="existing_case_walker", existing_case=ExistingCase.EXISTING
    )

    expected_steps = [
        "case_review",
        "payment",
        "service",
        "parties",
        "organize_documents",
        "document_checklist",
        "case_confirmation",
        "extraction_review",
        "upload_documents",
        "filing_path",
        "efile_options",
    ]
    current_url = reverse(expected_steps[0], kwargs={"jurisdiction": "illinois"})

    with (
        patch("efile.views.parties.get_party_types", return_value=PARTY_TYPES),
        patch("efile.views.organize_documents.draft_unavailable_message", return_value=""),
        patch("efile.views.document_checklist.draft_unavailable_message", return_value=""),
        patch("efile.views.service_contacts.draft_unavailable_message", return_value=""),
        patch("efile.views.case_confirmation.draft_unavailable_message", return_value=""),
        patch("efile.views.extraction_review.prepare_document_review", return_value=None),
    ):
        for index, step_name in enumerate(expected_steps[:-1]):
            response = client.get(current_url)
            assert response.status_code == 200, f"Step {step_name} returned {response.status_code}"
            next_back = _back_href(response)
            expected_next_path = reverse(expected_steps[index + 1], kwargs={"jurisdiction": "illinois"})
            assert urlsplit(next_back).path == expected_next_path
            current_url = next_back

        final_response = client.get(current_url)
        assert final_response.status_code == 200

    # Walking back must not clear the confirmed court case.
    draft.refresh_from_db()
    assert draft.previous_case_id == "case-track-1"
    assert draft.docket_number == "2026-L-0001"


@pytest.mark.django_db
def test_service_back_skips_incomplete_party_details(client, django_user_model):
    draft = _setup_signed_in_draft(
        client, django_user_model, username="service_back_user", existing_case=ExistingCase.NEW
    )
    # Add an incomplete party so PARTY_DETAILS appears in get_visible_workflow.
    FilingParty.objects.create(draft=draft, role="other", first_name="Alex", last_name="", party_type="")

    with (
        patch("efile.views.service_contacts.draft_unavailable_message", return_value=""),
        patch("efile.views.parties.get_party_types", return_value=PARTY_TYPES),
        patch("efile.services.people.get_party_types", return_value=PARTY_TYPES),
    ):
        service_page = client.get(reverse("service", kwargs={"jurisdiction": "illinois"}))
        assert service_page.status_code == 200
        back = _back_href(service_page)
        assert urlsplit(back).path == reverse("parties", kwargs={"jurisdiction": "illinois"})
        parties_page = client.get(back)
        assert parties_page.status_code == 200


@pytest.mark.django_db
def test_service_back_clears_stale_case_questions_flag_and_reaches_parties(client, django_user_model):
    draft = _setup_signed_in_draft(
        client,
        django_user_model,
        username="service_stale_questions_user",
        existing_case=ExistingCase.NEW,
        supplemental_fields={"_case_questions_required": True, "_filing_path_source": "question"},
    )

    with (
        patch("efile.views.service_contacts.draft_unavailable_message", return_value=""),
        patch("efile.views.parties.get_party_types", return_value=PARTY_TYPES),
        patch("efile.services.appeals.is_new_appeal", return_value=False),
    ):
        service_page = client.get(reverse("service", kwargs={"jurisdiction": "illinois"}))
        assert service_page.status_code == 200
        back = _back_href(service_page)
        assert urlsplit(back).path == reverse("case_questions", kwargs={"jurisdiction": "illinois"})
        assert "back=1" in back
        response = client.get(back, follow=True)
        assert response.status_code == 200
        assert urlsplit(response.redirect_chain[-1][0]).path == reverse("parties", kwargs={"jurisdiction": "illinois"})
        draft.refresh_from_db()
        assert draft.supplemental_fields["_case_questions_required"] is False


@pytest.mark.django_db
def test_service_back_goes_to_case_questions_when_required(client, django_user_model):
    draft = _setup_signed_in_draft(
        client,
        django_user_model,
        username="service_questions_user",
        existing_case=ExistingCase.NEW,
        supplemental_fields={"_case_questions_required": True, "_filing_path_source": "question"},
    )
    draft.documents.update(filing_requires_amount_in_controversy=True)

    with (
        patch("efile.views.service_contacts.draft_unavailable_message", return_value=""),
        patch("efile.views.parties.get_party_types", return_value=PARTY_TYPES),
        patch("efile.services.appeals.is_new_appeal", return_value=False),
    ):
        service_page = client.get(reverse("service", kwargs={"jurisdiction": "illinois"}))
        assert service_page.status_code == 200
        back = _back_href(service_page)
        assert urlsplit(back).path == reverse("case_questions", kwargs={"jurisdiction": "illinois"})
        questions_page = client.get(back)
        assert questions_page.status_code == 200
        back_from_questions = _back_href(questions_page)
        assert urlsplit(back_from_questions).path == reverse("parties", kwargs={"jurisdiction": "illinois"})
        parties_page = client.get(back_from_questions)
        assert parties_page.status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("view_name", ["document_checklist", "case_confirmation", "payment"])
def test_review_detour_back_button_returns_to_review(client, django_user_model, view_name):
    existing_case = ExistingCase.EXISTING if view_name == "case_confirmation" else ExistingCase.NEW
    _setup_signed_in_draft(client, django_user_model, username=f"detour_{view_name}", existing_case=existing_case)

    with (
        patch("efile.views.document_checklist.draft_unavailable_message", return_value=""),
        patch("efile.views.case_confirmation.draft_unavailable_message", return_value=""),
    ):
        url = reverse(view_name, kwargs={"jurisdiction": "illinois"}) + "?return_to=review"
        response = client.get(url)
        assert response.status_code == 200
        back = _back_href(response)
        assert urlsplit(back).path == reverse("case_review", kwargs={"jurisdiction": "illinois"})


@pytest.mark.django_db
def test_unconfirmed_case_lookup_review_detour_back_goes_to_extraction_review(client, django_user_model):
    draft = _setup_signed_in_draft(
        client, django_user_model, username="detour_unconfirmed_lookup", existing_case=ExistingCase.EXISTING
    )
    draft.previous_case_id = ""
    draft.docket_number = ""
    draft.existing_case_snapshot = {}
    draft.save(update_fields=["previous_case_id", "docket_number", "existing_case_snapshot"])

    url = reverse("case_lookup", kwargs={"jurisdiction": "illinois"}) + "?return_to=review"
    response = client.get(url)
    assert response.status_code == 200
    back = _back_href(response)
    assert urlsplit(back).path == reverse("extraction_review", kwargs={"jurisdiction": "illinois"})
    assert "return_to=review" in back


@pytest.mark.django_db
def test_document_checklist_review_detour_has_distinct_back_and_submit_labels(client, django_user_model):
    _setup_signed_in_draft(client, django_user_model, username="checklist_labels_user", existing_case=ExistingCase.NEW)
    with patch("efile.views.document_checklist.draft_unavailable_message", return_value=""):
        response = client.get(reverse("document_checklist", kwargs={"jurisdiction": "illinois"}) + "?return_to=review")
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, "html.parser")
    back_link = soup.select_one(".workflow-actions a")
    submit_button = soup.select_one(".workflow-actions button[type='submit']")
    assert back_link is not None and back_link.get_text(" ", strip=True) == "Back to review"
    assert submit_button is not None and submit_button.get_text(" ", strip=True) == "Save and continue"


@pytest.mark.django_db
def test_case_confirmation_recovery_redirects_preserve_return_to(client, django_user_model):
    draft = _setup_signed_in_draft(
        client, django_user_model, username="confirmation_recovery_user", existing_case=ExistingCase.EXISTING
    )
    draft.previous_case_id = ""
    draft.docket_number = ""
    draft.save(update_fields=["previous_case_id", "docket_number"])

    response = client.get(reverse("case_confirmation", kwargs={"jurisdiction": "illinois"}) + "?return_to=review")
    assert response.status_code == 302
    assert urlsplit(response.url).path == reverse("case_lookup", kwargs={"jurisdiction": "illinois"})
    assert "return_to=review" in response.url
