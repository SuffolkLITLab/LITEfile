from unittest.mock import MagicMock, patch

import pytest
from django.urls import reverse

from efile.models import FilingDocument, FilingDraft
from efile.services.case_filing_types import case_fingerprint, permitted_filing_types
from efile.tests.helpers import loaded_case_snapshot, reviewed_document
from efile.tests.test_document_extractions import authorize
from efile.views.organize_documents import _save_document_details

pytestmark = pytest.mark.django_db


@pytest.fixture
def confirmed_case(client, django_user_model):
    user = django_user_model.objects.create_user(username="filing-finder", tyler_jurisdiction="vermont")
    draft = FilingDraft.objects.create(
        user=user,
        jurisdiction="vermont",
        existing_case="existing",
        court_code="court",
        previous_case_id="case",
        docket_number="number",
        case_category_code="civil",
        case_type_code="contract",
    )
    draft.existing_case_snapshot = loaded_case_snapshot(draft)
    draft.save()
    reviewed_document(draft=draft, role="lead", name="motion.pdf")
    authorize(client, draft)
    return draft


def test_only_subsequent_types_for_the_confirmed_case_are_requested(confirmed_case):
    response = MagicMock()
    response.json.return_value = [{"code": "motion", "name": "Motion"}]
    with patch("efile.services.case_filing_types.requests.get", return_value=response) as get:
        assert permitted_filing_types(confirmed_case)[0]["value"] == "motion"
    assert get.call_args.kwargs["params"] == {"initial": "false", "category_id": "civil", "type_id": "contract"}


@pytest.mark.parametrize("state", ["unconfirmed", "changed_classification"])
def test_unverified_identity_does_not_query_filing_types(confirmed_case, state):
    if state == "unconfirmed":
        confirmed_case.existing_case_snapshot["confirmed"] = False
    else:
        confirmed_case.case_type_code = "changed"
    with patch("efile.services.case_filing_types.requests.get") as get, pytest.raises(ValueError):
        permitted_filing_types(confirmed_case)
    get.assert_not_called()


@pytest.mark.parametrize("selected,stale", [("initial-complaint", False), ("motion", True), ("", False)])
def test_invalid_or_stale_choices_are_rejected_without_document_changes(confirmed_case, selected, stale):
    doc = confirmed_case.documents.get()
    with (
        patch(
            "efile.views.organize_documents.permitted_filing_types",
            return_value=[{"value": "motion", "text": "Motion"}],
        ),
        pytest.raises(ValueError, match=r"Choose a type of document \(filing code\) for" if not selected else None),
    ):
        _save_document_details(
            confirmed_case,
            [{"id": doc.pk, "filing_type": selected, "document_type": "public"}],
            doc.pk,
            confirmed_case_fingerprint="stale" if stale else case_fingerprint(confirmed_case),
        )
    doc.refresh_from_db()
    assert doc.filing_type_code == ""
    assert doc.role == FilingDocument.Role.LEAD


def test_dropdown_and_finder_selections_use_the_same_validated_save(confirmed_case):
    doc = confirmed_case.documents.get()
    with patch(
        "efile.views.organize_documents.permitted_filing_types",
        return_value=[{"value": "motion", "text": "Court motion"}],
    ):
        _save_document_details(
            confirmed_case,
            [{"id": doc.pk, "filing_type": "motion", "filing_type_name": "untrusted", "document_type": "public"}],
            doc.pk,
            confirmed_case_fingerprint=case_fingerprint(confirmed_case),
        )
    doc.refresh_from_db()
    assert (doc.filing_type_code, doc.filing_type_name) == ("motion", "Court motion")


def test_endpoint_uses_the_draft_instead_of_query_classification(client, confirmed_case):
    with patch("efile.views.case_filing_types.permitted_filing_types", return_value=[]) as choices:
        response = client.get(
            reverse("case_filing_types", kwargs={"jurisdiction": "vermont"}), {"court": "attacker", "initial": "true"}
        )
    assert response.status_code == 200
    assert choices.call_args.args[0].court_code == "court"


def test_court_is_asked_before_the_draft_is_locked(confirmed_case):
    doc = confirmed_case.documents.get()
    events = []
    lock = FilingDraft.objects.select_for_update

    def choices(_draft, *, token=None):
        events.append("court")
        return [{"value": "motion", "text": "Motion"}]

    def locking(*args, **kwargs):
        events.append("lock")
        return lock(*args, **kwargs)

    with (
        patch("efile.views.organize_documents.permitted_filing_types", side_effect=choices),
        patch.object(FilingDraft.objects, "select_for_update", side_effect=locking),
    ):
        _save_document_details(
            confirmed_case,
            [{"id": doc.pk, "filing_type": "motion", "document_type": "public"}],
            doc.pk,
            confirmed_case_fingerprint=case_fingerprint(confirmed_case),
        )
    assert events[:2] == ["court", "lock"]


@pytest.mark.parametrize("existing", [True, False])
def test_filing_codes_are_alphabetical_and_keep_court_metadata(confirmed_case, existing):
    from efile.services.document_choices import filing_choices

    if not existing:
        confirmed_case.existing_case = "new"
    response = MagicMock()
    response.json.return_value = [
        {"code": "z", "name": "Zoning"},
        {"code": "m", "name": "motion", "amountincontroversy": "Required"},
        {"code": "a", "name": "Appearance"},
        {"code": "b", "name": "Bond"},
    ]
    with patch("requests.get", return_value=response):
        choices = filing_choices(confirmed_case)
    assert [item["value"] for item in choices] == ["a", "b", "m", "z"]
    assert choices[2]["amountincontroversy"] == "Required"


@pytest.fixture
def masked_case(confirmed_case, client, settings):
    settings.EFSP_URL = "https://efile-test.suffolklitlab.org"
    settings.SUFFOLK_EFILE_API_KEY = "test-key"
    draft = confirmed_case
    draft.user.tyler_jurisdiction = draft.jurisdiction = "illinois"
    draft.user.save()
    draft.case_category_code = draft.case_type_code = "CONFIDENTIAL"
    draft.existing_case_snapshot = loaded_case_snapshot(draft)
    draft.save()
    authorize(client, draft)
    return draft


@pytest.fixture
def search_case():
    return {
        "caseDocketID": {"value": "number"},
        "caseTrackingID": {"value": "case"},
        "caseCategoryText": {"value": "100"},
        "rest": [
            {"value": {"caseCourt": {"identificationID": {"value": "court"}}}},
            {"value": {"caseTypeText": {"value": "200"}}},
        ],
    }


@pytest.mark.parametrize("required", [True, False])
def test_masked_case_uses_same_authenticated_choices_for_display_and_save(masked_case, client, required, search_case):
    draft = masked_case
    doc = draft.documents.get()
    query = {"jurisdiction": "illinois"}
    search = MagicMock(status_code=200)
    search.json.return_value = [{"value": search_case}]
    response = MagicMock(status_code=200)
    option = {"code": "specific", "name": "Appearance", "casecategory": "100", "casetypeid": "200"}
    if required:
        option["amountincontroversy"] = "Required"
    response.json.return_value = [option, {**option, "efspcode": "second mapping"}]
    selection = {
        "id": doc.pk,
        "filing_type": "generic",
        "document_type": "public",
        "requires_amount_in_controversy": not required,
    }
    payload = {"documents": [selection], "main_document_id": doc.pk, "case_fingerprint": case_fingerprint(draft)}
    url = reverse("organize_documents", kwargs=query)
    with (
        patch("efile.services.case_filing_types.requests.get", side_effect=[search, response] * 3) as get,
        patch("efile.views.organize_documents.validate_services", return_value=[]),
    ):
        choices = client.get(reverse("case_filing_types", kwargs=query), {"case_tracking_id": "other"})
        assert "no-store" in choices["Cache-Control"]
        assert [option["value"] for option in choices.json()["data"]] == ["specific"]
        assert set(choices.json()["data"][0]) <= {"code", "name", "text", "value", "amountincontroversy"}
        assert choices.json()["data"][0].get("amountincontroversy") == option.get("amountincontroversy")
        assert client.post(url, payload, content_type="application/json").status_code == 400
        doc.refresh_from_db()
        assert not doc.filing_type_code
        selection["filing_type"] = "specific"
        assert client.post(url, payload, content_type="application/json").status_code == 200

    doc.refresh_from_db()
    assert (doc.filing_type_code, doc.filing_type_name) == ("specific", "Appearance")
    assert doc.filing_requires_amount_in_controversy is required
    draft.refresh_from_db()
    assert draft.case_category_code == draft.case_type_code == "CONFIDENTIAL"
    assert get.call_count == 6
    for call in get.call_args_list[::2]:
        assert call.args[0].endswith("/jurisdictions/illinois/cases/courts/court/cases")
        assert call.kwargs["params"] == {"docket_number": "number"}
        assert call.kwargs["headers"]["tyler-token-illinois"] == "token"
        assert call.kwargs["headers"]["X-API-Key"] == "test-key"
        assert call.kwargs["allow_redirects"] is False
    for call in get.call_args_list[1::2]:
        assert call.args[0].endswith("/jurisdictions/illinois/codes/courts/court/filing_types/")
        assert call.kwargs["params"] == {"initial": "false", "category_id": "100", "type_id": "200"}
        assert "headers" not in call.kwargs


@pytest.mark.parametrize("status", [302, 401, 404, 503])
def test_failed_case_lookup_never_retries_with_generic_codes(masked_case, client, status):
    with patch("efile.services.case_filing_types.requests.get", return_value=MagicMock(status_code=status)) as get:
        response = client.get(reverse("case_filing_types", kwargs={"jurisdiction": "illinois"}))
    assert response.status_code == 409
    assert "no-store" in response["Cache-Control"]
    get.assert_called_once()


@pytest.mark.parametrize(
    "problem", ["empty", "ambiguous", "tracking", "docket", "court", "category", "type", "conflict"]
)
def test_unverified_classification_stops_before_code_lookup(masked_case, search_case, problem):
    records = [search_case]
    if problem == "empty":
        records = []
    elif problem == "ambiguous":
        records.append({**search_case, "caseTrackingID": "other"})
    elif problem == "tracking":
        search_case["caseTrackingID"] = "other"
    elif problem == "docket":
        search_case["caseDocketID"] = "other"
    elif problem == "court":
        search_case["rest"][0]["value"]["caseCourt"]["identificationID"] = "other"
    elif problem == "category":
        search_case["caseCategoryText"] = "CONFIDENTIAL"
    elif problem == "type":
        search_case["rest"][1]["value"]["caseTypeText"] = "SEALED"
    elif problem == "conflict":
        masked_case.case_category_code = "101"
        masked_case.existing_case_snapshot = loaded_case_snapshot(masked_case)

    with patch("efile.services.case_filing_types.requests.get") as get:
        get.return_value.status_code = 200
        get.return_value.json.return_value = records
        with pytest.raises(ValueError, match="could not check"):
            permitted_filing_types(masked_case, token="token")
    get.assert_called_once()


def test_masked_case_needs_credentials(masked_case):
    with patch("efile.services.case_filing_types.requests.get") as get, pytest.raises(ValueError):
        permitted_filing_types(masked_case)
    get.assert_not_called()
