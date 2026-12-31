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
        case_category_code="001",
        case_type_code="002",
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
    assert get.call_args.kwargs["params"] == {"initial": "false", "category_id": "001", "type_id": "002"}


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
        patch(
            "efile.services.case_filing_types.requests.get", side_effect=[search, response, response, response]
        ) as get,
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
    assert draft.existing_case_snapshot["verified_codes"] == ["100", "200"]
    assert get.call_count == 4
    call = get.call_args_list[0]
    assert call.args[0].endswith("/jurisdictions/illinois/cases/courts/court/cases")
    assert call.kwargs["params"] == {"docket_number": "number"}
    assert call.kwargs["headers"]["tyler-token-illinois"] == "token"
    assert call.kwargs["headers"]["X-API-Key"] == "test-key"
    assert call.kwargs["allow_redirects"] is False
    for call in get.call_args_list[1:]:
        assert call.args[0].endswith("/jurisdictions/illinois/codes/courts/court/filing_types/")
        assert call.kwargs["params"] == {"initial": "false", "category_id": "100", "type_id": "200"}
        assert "headers" not in call.kwargs


@pytest.mark.parametrize("status", [302, 401, 404, 503])
def test_failed_case_lookup_never_retries_with_generic_codes(masked_case, client, status):
    with patch("efile.services.case_filing_types.requests.get", return_value=MagicMock(status_code=status)) as get:
        response = client.get(reverse("case_filing_types", kwargs={"jurisdiction": "illinois"}))
    assert response.status_code == (401 if status == 401 else 409)
    assert "no-store" in response["Cache-Control"]
    get.assert_called_once()


@pytest.mark.parametrize(
    "problem", ["empty", "ambiguous", "tracking", "docket", "court", "category", "type", "conflict", "name", "unicode"]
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
    elif problem == "name":
        search_case["caseCategoryText"] = "Civil"
    elif problem == "unicode":
        search_case["caseCategoryText"] = "１２３"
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


def court_response(rows):
    response = MagicMock(status_code=200)
    response.json.return_value = rows
    return response


def test_empty_placeholders_do_not_hide_the_courts_codes(masked_case, search_case):
    search_case.update(caseTypeText=None, caseCourt=None)
    search_case["rest"][0]["value"]["caseCategoryText"] = {"value": ""}
    with patch("requests.get", side_effect=[court_response([search_case]), court_response([])]) as get:
        permitted_filing_types(masked_case, token="token")
    assert get.call_args.kwargs["params"] == {"initial": "false", "category_id": "100", "type_id": "200"}


@pytest.mark.parametrize("state", ["massachusetts", "vermont", "future"])
def test_masked_case_uses_configured_jurisdiction_and_preserves_leading_zeros(masked_case, state):
    draft = masked_case
    draft.jurisdiction = state
    draft.court_code = "county:division"
    draft.case_category_code = "001"
    draft.case_type_code = "**SECURED**"
    draft.existing_case_snapshot = loaded_case_snapshot(draft)
    draft.save()
    record = {
        "caseDocketID": "Num-ber",
        "caseTrackingID": draft.previous_case_id,
        "caseCourt": {"identificationID": draft.court_code},
        "caseCategoryText": "001",
        "caseTypeText": "00021",
    }
    with (
        patch("efile.utils.efsp_security.config_loader.get_available_jurisdictions", return_value=[state]),
        patch("requests.get", side_effect=[court_response([record]), court_response([])]) as get,
    ):
        assert permitted_filing_types(draft, token="private") == []
    search, choices = get.call_args_list
    assert f"/jurisdictions/{state}/cases/courts/county%3Adivision/" in search.args[0]
    assert search.kwargs["headers"][f"tyler-token-{state}"] == "private"
    assert f"/jurisdictions/{state}/codes/courts/county%3Adivision/" in choices.args[0]
    assert choices.kwargs["params"] == {"initial": "false", "category_id": "001", "type_id": "00021"}
    assert "headers" not in choices.kwargs


@pytest.mark.parametrize("variant", ["duplicate", "unrelated", "alternate", "no_docket", "lineage", "court_offline"])
def test_recheck_accepts_the_same_case_as_docket_search(masked_case, search_case, variant):
    draft = masked_case
    draft.docket_number = "2025OP000001"
    draft.existing_case_snapshot = loaded_case_snapshot(draft)
    search_case["caseDocketID"] = draft.docket_number
    rows = [search_case]
    if variant == "duplicate":
        rows.append(search_case.copy())
    elif variant == "unrelated":
        rows.append({**search_case, "caseDocketID": "2025OP000002", "caseTrackingID": "other"})
    elif variant == "no_docket":
        del search_case["caseDocketID"]
    elif variant == "lineage":
        draft.existing_case_snapshot["court_local_case_id"] = search_case["caseTrackingID"] = "local"

    draft.save()

    def lookup(url, *, params, **kwargs):
        if url.endswith("/cases"):
            if variant == "alternate" and params["docket_number"] != "2025OP1":
                return court_response([])
            response = court_response(rows.copy())
            if variant == "court_offline":
                response.status_code = 203
            return response
        assert params["type_id"] == "200"
        return court_response([{"code": "123", "name": "Answer"}])

    with patch("requests.get", side_effect=lookup):
        assert permitted_filing_types(draft, token="token")[0]["value"] == "123"


def test_conflicting_rows_for_one_case_block_classification(masked_case, search_case):
    records = [search_case, {**search_case, "caseCategoryText": "201"}]
    with patch("requests.get", return_value=court_response(records)) as get, pytest.raises(ValueError):
        permitted_filing_types(masked_case, token="token")
    get.assert_called_once()


def test_waiver_checklist_payment_and_confirmation_agree(client, masked_case, search_case):
    from efile.models import FilingPlan
    from efile.services.fee_estimates import estimate_fees
    from efile.services.filing_plans import filing_type_for_item
    from efile.tests.test_document_checks import checks, confirm
    from efile.tests.test_waiver_documents import endpoint

    draft = masked_case
    draft.plan = FilingPlan.objects.create(
        user=draft.user,
        jurisdiction=draft.jurisdiction,
        checklist={"fee_waiver": {}, "motion": {"filing_type_names": ["Motion"]}},
    )
    doc = draft.documents.get()
    catalog = [
        {"code": "internal", "name": "Fee waiver", "iscourtuseonly": True},
        {"code": "correct", "name": "Fee waiver", "casetypeid": "200", "fee": "15"},
        {"code": "motion", "name": "Motion"},
    ]
    with (
        patch("requests.get", side_effect=[court_response([search_case])] + [court_response(catalog)] * 5) as get,
        patch("efile.views.waiver_documents.waiver_document_choices", return_value=([], {})),
    ):
        response = client.get(endpoint(draft))
        assert "no-store" in response["Cache-Control"]
        assert response.json()["filing_types"] == [{"code": "correct", "name": "Fee waiver"}]
        selected = response.json()["selected"]
        draft.refresh_from_db(fields=["existing_case_snapshot"])
        assert filing_type_for_item(draft, "fee_waiver", token="token") == (selected, "Fee waiver")
        assert filing_type_for_item(draft, "motion", token="token") == ("motion", "Motion")
        assert client.post(checks(draft), confirm(doc, filing_type=selected)).status_code == 200
        assert estimate_fees(draft, token="token")["rows"][0]["amount"] == "~$15.00"
    for call in get.call_args_list[1:]:
        assert call.kwargs["params"]["type_id"] == "200"


def test_document_confirmation_rechecks_the_case_after_the_network_call(client, masked_case):
    from efile.tests.test_document_checks import checks, confirm

    doc = masked_case.documents.get()
    events = []
    lock = FilingDraft.objects.select_for_update

    def lookup(draft, **kwargs):
        events.append("court")
        FilingDraft.objects.filter(pk=draft.pk).update(previous_case_id="changed")
        return [{"value": "motion", "text": "Motion"}]

    def locking(*args, **kwargs):
        events.append("lock")
        return lock(*args, **kwargs)

    with (
        patch("efile.views.document_checks.filing_choices", side_effect=lookup),
        patch.object(FilingDraft.objects, "select_for_update", side_effect=locking),
    ):
        response = client.post(checks(masked_case), confirm(doc, filing_type="motion"))
    assert response.status_code == 409
    assert events == ["court", "lock"]
    doc.refresh_from_db()
    assert not doc.filing_type_code


@pytest.mark.parametrize("old_code", ["generic", "valid_but_missing_amount_rule"])
def test_resuming_an_old_draft_requires_current_choices_before_submission(client, masked_case, search_case, old_code):
    draft = masked_case
    draft.selected_payment_account_id = "payment"
    draft.save()
    draft.documents.update(filing_type_code=old_code)
    option = {"code": "valid_but_missing_amount_rule", "name": "Motion"}
    catalog = [option, {**option, "name": "Another label", "amountincontroversy": "Required"}]
    with (
        patch("requests.get", side_effect=[court_response([search_case]), court_response(catalog)] * 2),
        patch("efile.views.submission._claim_for_submission") as claim,
    ):
        review = client.get(reverse("case_review", args=[draft.jurisdiction]))
        assert review.status_code == 302 and "organize-documents" in review.url
        submit = client.post(reverse("submit_final_filing"), {}, content_type="application/json")
    assert submit.status_code == 412
    assert "Organize documents" in submit.json()["error"]
    claim.assert_not_called()


def test_masked_party_roles_and_corrections_use_the_same_verified_type(masked_case, search_case):
    from efile.services.corrections import metadata_issues
    from efile.services.people import get_party_types

    draft = masked_case
    draft.documents.update(filing_type_code="motion")
    with patch(
        "requests.get", side_effect=[court_response([search_case]), court_response([{"code": "1", "name": "Party"}])]
    ) as get:
        assert get_party_types(draft, token="token")[0]["code"] == "1"
        assert get.call_args.args[0].endswith("/case_types/200/party_types")
    with (
        patch(
            "requests.get",
            side_effect=[court_response([{"code": "motion", "name": "Motion"}])],
        ) as get,
        patch("efile.services.efsp_payload._EfspLookups.get", return_value=[]) as lookup,
    ):
        metadata_issues(draft, token="token")
    urls = [call.args[0] for call in lookup.call_args_list]
    assert all("CONFIDENTIAL" not in url for url in urls)
    assert any("case_types/?category_id=100&timing=Subsequent" in url for url in urls)
    assert get.call_args.kwargs["params"] == {"initial": "false", "category_id": "100", "type_id": "200"}


def test_expired_login_on_a_correction_requires_sign_in_at_review_and_submit(client, masked_case):
    draft = masked_case
    draft.correction_of = FilingDraft.objects.create(user=draft.user, jurisdiction=draft.jurisdiction)
    draft.save()
    with (
        patch("requests.get", return_value=MagicMock(status_code=401)),
        patch("efile.views.submission._claim_for_submission") as claim,
    ):
        review = client.get(reverse("case_review", args=[draft.jurisdiction]))
        submit = client.post(reverse("submit_final_filing"), {}, content_type="application/json")
    assert review.status_code == 302 and review.url == reverse("efile_login", args=[draft.jurisdiction])
    assert submit.status_code == 401
    claim.assert_not_called()


def test_expired_login_asks_the_filer_to_sign_in_before_saving(client, masked_case):
    from efile.tests.test_document_checks import checks, confirm

    doc = masked_case.documents.get()
    with patch("requests.get", return_value=MagicMock(status_code=401)) as get:
        response = client.post(checks(masked_case), confirm(doc, filing_type="generic"))
    assert response.status_code == 401
    assert "Sign in again" in response.json()["error"]
    get.assert_called_once()


def test_display_labels_never_become_lookup_ids_or_replace_confirmed_case_codes(client, masked_case, search_case):
    draft = masked_case
    draft.case_category_code = "Civil"
    draft.case_type_code = "Small Claims"
    draft.existing_case_snapshot = loaded_case_snapshot(draft)
    draft.save()
    search_case["caseCategoryText"] = "0007"
    search_case["rest"][1]["value"]["caseTypeText"] = "07233"
    with patch(
        "requests.get",
        side_effect=[court_response([search_case]), court_response([{"code": "7631", "name": "Motion"}])],
    ) as get:
        result = client.get(
            reverse("case_filing_types", args=[draft.jurisdiction]), {"category_id": "99", "type_id": "98"}
        )
    assert result.status_code == 200
    assert get.call_args.kwargs["params"] == {"initial": "false", "category_id": "0007", "type_id": "07233"}
    assert "07233" not in result.content.decode()


def test_initial_lookup_does_not_use_labels_in_code_urls(client, masked_case, search_case):
    search_case["caseCategoryText"] = "Civil"
    search_case["rest"][1]["value"]["caseTypeText"] = "Family"
    with patch("requests.get", return_value=court_response([{"value": search_case}])) as get:
        result = client.get(
            "/api/suffolk/lookup-case/",
            {"jurisdiction": masked_case.jurisdiction, "court": "court", "caseNumber": "number"},
        )
    assert result.json()["caseInfo"]["caseTrackingID"] == "case"
    assert "caseCategoryCode" not in result.json()["caseInfo"]
    assert "caseTypeCode" not in result.json()["caseInfo"]
    assert "fullResponse" not in result.json()
    assert "no-store" in result["Cache-Control"]
    get.assert_called_once()


def test_lookup_outage_preserves_the_submitted_choice_without_saving_it(client, masked_case):
    import requests

    doc = masked_case.documents.get()
    data = {
        "case_fingerprint": case_fingerprint(masked_case),
        "document_id": [doc.pk],
        "existing_case": "existing",
        f"document_type_{doc.pk}": "73803",
    }
    with patch("requests.get", side_effect=requests.Timeout):
        response = client.post(reverse("extraction_review", args=["illinois"]), data)
    assert response.status_code == 200
    assert response.context["documents"][0].filing_type_code == "73803"
    doc.refresh_from_db()
    assert not doc.filing_type_code


def test_stale_case_can_render_navigation_but_cannot_offer_party_roles(confirmed_case):
    from efile.services.people import get_party_types

    confirmed_case.case_type_code = "999"
    with patch("requests.get") as get:
        assert get_party_types(confirmed_case) == []
        with pytest.raises(ValueError, match="Confirm the court case again"):
            get_party_types(confirmed_case, token="token")
    get.assert_not_called()


@pytest.mark.parametrize("visible_category", [True, False])
def test_search_keeps_ids_server_side_and_confirmation_masks_only_hidden_fields(
    client, masked_case, search_case, visible_category
):
    from django.utils import timezone

    from efile.services.drafts import draft_snapshot, read_case_data

    draft = masked_case
    draft.existing_case_snapshot = {}
    draft.save()
    search_case["caseCategoryText"] = "001531"
    search_case["rest"][1]["value"]["caseTypeText"] = "000891"
    with patch("requests.get", return_value=court_response([search_case])) as get:
        lookup = client.get(
            "/api/suffolk/lookup-case/",
            {"jurisdiction": draft.jurisdiction, "court": "court", "caseNumber": "number"},
        )
    get.assert_called_once()
    assert lookup.json()["success"]
    assert b"001531" not in lookup.content and b"000891" not in lookup.content
    response = client.post(
        reverse("case_lookup", args=[draft.jurisdiction]),
        {
            "court": "court",
            "case_tracking_id": "case",
            "case_docket_id": "number",
            "case_type_name": "Private name",
            "case_type_code": "999",
            "verified_codes": ["998", "999"],
        },
        content_type="application/json",
    )
    assert response.status_code == 200
    snapshot = loaded_case_snapshot(draft, confirmed=False)
    snapshot.update(jurisdiction=draft.jurisdiction, retrieved_at=timezone.now().isoformat())
    if visible_category:
        snapshot["case_category_code"] = "001531"
    url = reverse("case_confirmation", args=[draft.jurisdiction])
    with (
        patch("efile.services.existing_cases.fetch_case", return_value=snapshot),
        patch("requests.get", return_value=court_response({"name": "Visible category"})) as names,
    ):
        preview = client.get(url)
        assert preview.status_code == 200
        assert b"CONFIDENTIAL" in preview.content
        assert b"Private name" not in preview.content and b"000891" not in preview.content
        assert (b"Visible category" in preview.content) is visible_category
        assert names.call_count == int(visible_category)
        assert client.post(url, {"confirmed": "yes"}).status_code == 302

    draft.refresh_from_db()
    assert "case_search" not in client.session
    assert draft.existing_case_snapshot["verified_codes"] == ["001531", "000891"]
    assert draft.case_type_code == draft.case_type_name == "CONFIDENTIAL"
    assert draft.case_category_name == ("Visible category" if visible_category else "CONFIDENTIAL")
    for public in (draft_snapshot(draft), read_case_data(draft)):
        assert public is not None
        assert "000891" not in str(public) and "verified_codes" not in public
    with patch(
        "requests.get", return_value=court_response([{"code": "1", "name": "Motion", "casetypeid": "000891"}])
    ) as get:
        choices = client.get(reverse("case_filing_types", args=[draft.jurisdiction]))
    get.assert_called_once()
    assert get.call_args.kwargs["params"] == {"initial": "false", "category_id": "001531", "type_id": "000891"}
    assert choices.status_code == 200 and b"000891" not in choices.content


def test_submit_rechecks_saved_ids_before_claiming_the_filing(client, masked_case, search_case):
    masked_case.existing_case_snapshot["verified_codes"] = ["100", "201"]
    masked_case.save()
    with (
        patch("requests.get", return_value=court_response([search_case])) as get,
        patch("efile.views.submission._claim_for_submission") as claim,
    ):
        submit = client.post(reverse("submit_final_filing"), {}, content_type="application/json")
    assert submit.status_code == 412
    get.assert_called_once()
    assert get.call_args.args[0].endswith("/cases")
    claim.assert_not_called()
    masked_case.refresh_from_db()
    assert not masked_case.existing_case_snapshot["confirmed"]
    assert "verified_codes" not in masked_case.existing_case_snapshot

    # Follow the recovery link, keep the same court case and use the fresh pair.
    url = submit.json()["error_actions"][0]["url"]
    from django.utils import timezone

    snapshot = {**loaded_case_snapshot(masked_case, confirmed=False), "retrieved_at": timezone.now().isoformat()}
    with patch("efile.services.existing_cases.fetch_case", return_value=snapshot) as fetch:
        assert client.get(url).status_code == 200
        assert client.post(url, {"confirmed": "yes"}).status_code == 302
    fetch.assert_called_once()
    with patch("requests.get", side_effect=[court_response([search_case]), court_response([])]) as get:
        assert client.get(reverse("case_filing_types", args=[masked_case.jurisdiction])).status_code == 200
    assert get.call_args.kwargs["params"]["type_id"] == "200"
    masked_case.refresh_from_db()
    assert masked_case.existing_case_snapshot["verified_codes"] == ["100", "200"]


def test_older_draft_cannot_reveal_a_search_name_or_cache_another_cases_ids(client, masked_case, search_case):
    masked_case.case_type_name = "Private search name"
    masked_case.save()
    preview = client.get(reverse("case_confirmation", args=[masked_case.jurisdiction]))
    assert preview.status_code == 200 and b"Private search name" not in preview.content
    assert b"CONFIDENTIAL" in preview.content

    def changed_case(*args, **kwargs):
        FilingDraft.objects.filter(pk=masked_case.pk).update(previous_case_id="other", existing_case_snapshot={})
        return court_response([search_case])

    with patch("requests.get", side_effect=changed_case) as get:
        result = client.get(reverse("case_filing_types", args=[masked_case.jurisdiction]))
    assert result.status_code == 409
    get.assert_called_once()
    masked_case.refresh_from_db()
    assert not masked_case.existing_case_snapshot


@pytest.mark.parametrize("mismatch", ["tracking_id", "court", "docket_number", "jurisdiction", "source_environment"])
def test_another_tabs_search_cannot_supply_private_codes(masked_case, mismatch):
    from efile.services.existing_cases import load_case

    snapshot = loaded_case_snapshot(masked_case, confirmed=False)
    snapshot["jurisdiction"] = masked_case.jurisdiction
    search = {**snapshot, "verified_codes": ["100", "200"], mismatch: "other"}
    with patch("efile.services.existing_cases.fetch_case", return_value=snapshot):
        load_case(masked_case, "token", search=search)
    assert "verified_codes" not in masked_case.existing_case_snapshot


def test_fee_receipt_keeps_amounts_and_omits_hidden_classification(client, masked_case):
    from efile.tests.test_fee_quotes import FEES_URL, FakeResponse, efsp_fee_response

    receipt = efsp_fee_response("9.00", ("Court fee", "9.00"))
    response = {**receipt, "caseCategoryName": "Private name", "caseTypeCode": "000891"}
    with (
        patch("efile.api.filing_views.prepare_efile_payload"),
        patch("efile.api.filing_views.validate_filing_payment"),
        patch("requests.post", return_value=FakeResponse(200, response)),
    ):
        result = client.post(
            FEES_URL,
            {"efile_data": {"al_court_bundle": []}, "payment_account_id": "pay-123"},
            content_type="application/json",
        )
    assert result.status_code == 200
    assert result.json()["api_response"] == receipt


@pytest.mark.parametrize("status", [FilingDraft.Status.ERROR, FilingDraft.Status.SUBMITTING])
@pytest.mark.parametrize("correction", [True, False])
def test_review_warns_when_the_court_may_already_have_the_filing(client, masked_case, status, correction):
    draft = masked_case
    draft.selected_payment_account_id = "payment"
    draft.status = status
    if correction:
        draft.correction_of = FilingDraft.objects.create(user=draft.user, jurisdiction=draft.jurisdiction)
    draft.save()
    with patch("efile.services.case_filing_types.lookup_docket_records") as search:
        review = client.get(reverse("case_review", args=[draft.jurisdiction]))
    assert review.status_code == 200
    assert review.context["submission_outcome_unknown"]
    search.assert_not_called()


def test_review_prices_a_correction_with_the_ids_it_just_loaded(client, masked_case, search_case):
    from efile.services.fee_quotes import fee_inputs_token

    draft = masked_case
    draft.correction_of = FilingDraft.objects.create(user=draft.user, jurisdiction=draft.jurisdiction)
    draft.save()
    draft.documents.update(filing_type_code="motion")
    with (
        patch(
            "requests.get",
            side_effect=[court_response([search_case]), court_response([{"code": "motion", "name": "Motion"}])],
        ),
        patch("efile.services.efsp_payload._EfspLookups.get", return_value=[]),
        patch("efile.services.corrections.storage_issues", return_value=[]),
    ):
        review = client.get(reverse("case_review", args=[draft.jurisdiction]))
    draft.refresh_from_db()
    assert draft.existing_case_snapshot["verified_codes"] == ["100", "200"]
    assert review.context["fee_inputs_token"] == fee_inputs_token(draft)


def test_failed_document_save_does_not_redisplay_an_old_search_name(client, masked_case):
    import requests

    draft = masked_case
    draft.case_type_name = "Hidden search name"
    draft.extracted_guesses = {"case type": "Hidden search name"}
    draft.save()
    pk = draft.documents.get().pk
    with patch("requests.get", side_effect=requests.Timeout):
        page = client.post(
            reverse("extraction_review", args=[draft.jurisdiction]),
            {
                "existing_case": "existing",
                "docket_number": draft.docket_number,
                "document_id": pk,
                "case_fingerprint": case_fingerprint(draft),
                f"document_type_{pk}": "123",
            },
        )
    assert b"CONFIDENTIAL" in page.content
    assert b"Hidden search name" not in page.content
    assert "Hidden search name" not in str(page.context["filing_draft"])


def test_retry_resolves_public_names_even_without_the_search_result(client, confirmed_case):
    from efile.services.existing_cases import CaseImportError

    draft = confirmed_case
    snapshot = {**loaded_case_snapshot(draft, confirmed=False), "jurisdiction": draft.jurisdiction}
    draft.existing_case_snapshot = {}
    draft.case_type_code = draft.case_category_code = ""
    draft.save()
    url = reverse("case_confirmation", args=[draft.jurisdiction])
    with (
        patch("efile.services.existing_cases.fetch_case", side_effect=[CaseImportError("Timeout"), snapshot]),
        patch("requests.get", side_effect=[court_response({"name": "Civil"}), court_response({"name": "Contract"})]),
    ):
        assert b"Timeout" in client.get(url).content
        assert client.post(url, {"confirmed": "yes"}).status_code == 302
    draft.refresh_from_db()
    assert (draft.case_category_name, draft.case_type_name) == ("Civil", "Contract")
