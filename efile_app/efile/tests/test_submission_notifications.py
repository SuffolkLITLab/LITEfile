import uuid
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.test import RequestFactory
from django.urls import reverse

from efile.models import FilingDocument, FilingMetadataEvent
from efile.services.submission_notifications import (
    PROXY_EMAIL_FIELDS,
    strip_client_email_fields,
    submission_email_fields,
)
from efile.utils.config_loader import config_loader

PUBLIC_ID = uuid.UUID("6b0f2a8e-6d0c-4f1e-9a51-0c2b9f3c1a7d")


def fake_draft(**values):
    """A submitted draft's notification inputs, with no uploaded documents."""
    defaults = {
        "pk": 12,
        "public_id": PUBLIC_ID,
        "court_code": "unknown",
        "jurisdiction": "illinois",
        "selected_payment_account_type": "CC",
        "documents": FilingDocument.objects.none(),
        "metadata_events": FilingMetadataEvent.objects.none(),
    }
    return SimpleNamespace(**{**defaults, **values})


def test_notification_fields_are_enabled_only_for_illinois():
    request = RequestFactory().get("/")
    draft = fake_draft(selected_payment_account_type="WV", court_code="unknown")

    config = config_loader.load_jurisdiction_config("illinois")
    fields = submission_email_fields(request, draft, "illinois", config)
    assert fields["from_email"] == "no-reply@litefile.org"
    assert fields["email_confirmation_subject"]
    assert "Envelope number: {{ envelope_id" in fields["email_confirmation_contents"]
    assert "Illinois Court Help" in fields["email_confirmation_contents"]

    for jurisdiction in ("massachusetts", "vermont"):
        config = config_loader.load_jurisdiction_config(jurisdiction)
        assert submission_email_fields(request, draft, jurisdiction, config) == {}


def test_plain_text_fallback_links_to_tracker_and_waiver_source():
    request = RequestFactory().get("/", HTTP_HOST="testserver")
    draft = fake_draft(selected_payment_account_type="WV", court_code="unknown")
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = True
    config["submission_notifications"]["format"] = "plain_text"
    config["submission_notifications"]["templates"]["from_email"] = "noreply@example.com"
    config["fee_waiver"]["source_url"] = "https://example.test/waiver"

    fields = submission_email_fields(request, draft, "illinois", config)
    tracker_url = request.build_absolute_uri(reverse("submission_tracker", kwargs={"public_id": PUBLIC_ID}))

    assert set(fields) == set(PROXY_EMAIL_FIELDS)
    assert "noreply@example.com" in fields["from_email"]
    assert tracker_url in fields["email_confirmation_contents"]
    assert "submitting documentation or attending a hearing" in fields["email_confirmation_contents"]
    assert "If you applied for a fee waiver" in fields["email_confirmation_contents"]
    assert "Illinois Court Help" in fields["email_confirmation_contents"]
    assert "833-411-1121" in fields["email_confirmation_contents"]
    assert "\n" in fields["email_confirmation_contents"]
    assert all("<" not in value and ">" not in value for value in fields.values())
    assert fields["email_confirmation_contents"].count(tracker_url) == 1
    assert "accepted by the clerk" in fields["acceptance_contents"]
    assert "A filing in your submission" in fields["acceptance_contents"]
    neutral = fields["neutral_contents"]
    assert 'status|lower == "returned"' in neutral
    assert 'status|lower == "returned for changes"' in neutral
    assert 'status|lower == "returned to filer"' in neutral
    assert '"return" in status|lower' not in neutral


def test_waiver_note_is_omitted_when_no_waiver_was_selected():
    request = RequestFactory().get("/", HTTP_HOST="testserver")
    draft = fake_draft(selected_payment_account_type="CC", court_code="unknown")
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = True
    config["fee_waiver"]["source_url"] = "https://example.test/waiver"

    fields = submission_email_fields(request, draft, "illinois", config)

    assert "waiver" not in fields["email_confirmation_contents"].lower()


def test_html_notifications_include_progress_and_escape_contact_markup():
    from bs4 import BeautifulSoup

    request = RequestFactory().get("/", HTTP_HOST="testserver")
    config = deepcopy(config_loader.load_jurisdiction_config("massachusetts"))
    config["submission_notifications"]["enabled"] = True
    with patch(
        "efile.services.submission_notifications.court_contact",
        return_value={"name": '<img src=x onerror="alert(1)"> {{name}} & help'},
    ):
        fields = submission_email_fields(request, fake_draft(), "massachusetts", config)
    for field, outcome in (
        ("email_confirmation_contents", "Received"),
        ("acceptance_contents", "Accepted"),
        ("rejected_contents", "Returned for changes"),
    ):
        assert fields[field].startswith("<!DOCTYPE html>")
        soup = BeautifulSoup(fields[field], "html.parser")
        assert not soup.find("img")
        assert '<img src=x onerror="alert(1)">' in soup.get_text()
        stages = soup.select('table[aria-label="Filing progress"] td')
        assert len(stages) == 4
        current = [stage for stage in stages if "Current" in stage.get_text()]
        assert len(current) == 1 and outcome in current[0].get_text()
        assert soup.find("a", href=f"http://testserver/submissions/{PUBLIC_ID}/")
    assert not fields["email_confirmation_subject"].startswith("<!DOCTYPE")


def test_email_timing_has_sourced_estimates_and_hours_without_invented_event_times():
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = True
    fields = submission_email_fields(RequestFactory().get("/"), fake_draft(court_code="adams"), "illinois", config)
    body = fields["email_confirmation_contents"]
    assert "1–2 days" in body
    assert "8:15 a.m.–4:30 p.m." not in body
    assert "Courts are closed on Saturdays and Sundays." in body
    assert "Court hours" in body
    assert "Stage times appear when available" not in body
    assert "Typically" not in fields["acceptance_contents"]


def test_email_timing_cannot_introduce_html_or_proxy_template_expressions():
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = True
    config["filing_timing"]["review"] = {
        "label": "{{name}} <script>alert(1)</script>",
        "source_url": 'https://example.test/{{status}}?q="test"',
    }
    fields = submission_email_fields(RequestFactory().get("/"), fake_draft(), "illinois", config)
    body = fields["email_confirmation_contents"]
    assert "{{name}}" not in body and "{{status}}" not in body
    assert "<script>" not in body
    assert "%7B%7Bname%7D%7D" in body and "&lt;script&gt;" in body
    assert "&quot;test&quot;" in body


def test_waiver_document_counts_as_a_waiver_request():
    request = RequestFactory().get("/", HTTP_HOST="testserver")
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = True

    with patch("efile.services.submission_notifications.has_waiver_document", return_value=True):
        fields = submission_email_fields(request, fake_draft(), "illinois", config)

    assert "If you applied for a fee waiver" in fields["email_confirmation_contents"]


def test_default_templates_are_available_for_another_enabled_jurisdiction():
    request = RequestFactory().get("/", HTTP_HOST="testserver")
    draft = fake_draft(selected_payment_account_type="CC", court_code="unknown")
    config = deepcopy(config_loader.load_jurisdiction_config("massachusetts"))
    config["submission_notifications"]["enabled"] = True
    config["submission_notifications"]["templates"]["from_email"] = "noreply@example.com"

    fields = submission_email_fields(request, draft, "massachusetts", config)

    assert set(fields) == set(PROXY_EMAIL_FIELDS)
    assert "This is not court acceptance" in fields["email_confirmation_contents"]
    assert "mass.gov/orgs/court-service-centers" in fields["email_confirmation_contents"]


def test_client_cannot_supply_proxy_email_templates_or_change_other_data():
    filing = {field: "<script>browser copy</script>" for field in PROXY_EMAIL_FIELDS}
    filing["al_court_bundle"] = [{"filing_type": "123"}]
    filing["email"] = "lead@example.test"

    strip_client_email_fields(filing)

    assert not set(PROXY_EMAIL_FIELDS).intersection(filing)
    assert filing["al_court_bundle"] == [{"filing_type": "123"}]
    assert filing["email"] == "lead@example.test"


def test_notification_copy_escapes_template_injection_in_configured_values():
    request = RequestFactory().get("/", HTTP_HOST="testserver")
    draft = fake_draft(selected_payment_account_type="WV", court_code="unknown")
    config = deepcopy(config_loader.load_jurisdiction_config("massachusetts"))
    config["submission_notifications"]["enabled"] = True
    config["fee_waiver"]["source_url"] = "https://example.test/{{name}}"

    with patch("efile.services.submission_notifications.court_contact", return_value={"name": "{{name}}"}):
        fields = submission_email_fields(request, draft, "massachusetts", config)

    assert all("{{" not in value and "}}" not in value for value in fields.values())
    assert "%7B%7Bname%7D%7D" in fields["email_confirmation_contents"]


@pytest.mark.parametrize("enabled", [False, True])
def test_forwarded_payload_strips_client_templates_and_preserves_lead_contact(enabled):
    from efile.views import session_api

    request = RequestFactory().post("/", HTTP_HOST="testserver")
    request.session = SessionStore()
    request.session.update({"jurisdiction": "illinois", "auth_tokens": {}})
    draft = fake_draft(court_code="court-A", selected_payment_account_type="CC")
    efile_data = {
        "al_court_bundle": [],
        "users": [{"is_form_filler": True, "email": "filer@example.test"}],
        "lead_contact": {"name": {"first": "Filer"}, "email": "lead@example.test"},
        **{field: "client-controlled" for field in PROXY_EMAIL_FIELDS},
    }
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = enabled
    config["submission_notifications"]["templates"]["from_email"] = "noreply@example.com"
    api_response = SimpleNamespace(status_code=201, json=lambda: {"envelopeId": "env-1"})

    with (
        patch.object(session_api, "get_case_data", return_value={"court": "court-A"}),
        patch.object(session_api, "get_upload_data", return_value={"files": ["document"]}),
        patch.object(session_api, "outgoing_unavailable_message", return_value=""),
        patch.object(session_api, "prepare_efile_payload"),
        patch.object(session_api, "get_current_draft", return_value=draft),
        patch.object(session_api.config_loader, "load_jurisdiction_config", return_value=config),
        patch("requests.post", return_value=api_response) as post,
    ):
        result = session_api.forward_final_filing(request, {"efile_data": efile_data})

    sent = post.call_args.kwargs["json"]
    assert "lead_contact" in sent
    assert sent["lead_contact"]["email"] == "lead@example.test"
    assert sent["users"][0]["email"] == "filer@example.test"
    assert "email" not in sent
    if enabled:
        assert set(PROXY_EMAIL_FIELDS).issubset(sent)
        assert "client-controlled" not in str(sent)
    else:
        assert not set(PROXY_EMAIL_FIELDS).intersection(sent)
    assert result.status_code == 200


def test_notification_config_error_does_not_block_or_retry_filing():
    from efile.views import session_api

    request = RequestFactory().post("/", HTTP_HOST="testserver")
    request.session = SessionStore()
    request.session.update({"jurisdiction": "illinois", "auth_tokens": {}})
    draft = fake_draft(court_code="court-A", selected_payment_account_type="CC")
    efile_data = {"al_court_bundle": [], "lead_contact": {"email": "lead@example.test"}}
    api_response = SimpleNamespace(status_code=201, json=lambda: {"envelopeId": "env-1"})

    with (
        patch.object(session_api, "get_case_data", return_value={"court": "court-A"}),
        patch.object(session_api, "get_upload_data", return_value={"files": ["document"]}),
        patch.object(session_api, "outgoing_unavailable_message", return_value=""),
        patch.object(session_api, "prepare_efile_payload"),
        patch.object(session_api, "get_current_draft", return_value=draft),
        patch.object(session_api.config_loader, "load_jurisdiction_config", side_effect=ValueError("bad config")),
        patch("requests.post", return_value=api_response) as post,
    ):
        result = session_api.forward_final_filing(request, {"efile_data": efile_data})

    assert result.status_code == 200
    assert post.call_count == 1


def test_missing_optional_contacts_and_waiver_url_leave_no_empty_labels():
    config = deepcopy(config_loader.load_jurisdiction_config("massachusetts"))
    config["submission_notifications"]["enabled"] = True
    config["submission_notifications"]["templates"]["from_email"] = "noreply@example.com"
    config.pop("fee_waiver", None)
    request = RequestFactory().get("/", HTTP_HOST="testserver")
    draft = fake_draft(selected_payment_account_type="WV", court_code="unknown")
    with patch("efile.services.submission_notifications.court_contact", return_value={}):
        fields = submission_email_fields(request, draft, "massachusetts", config)
    confirmation = fields["email_confirmation_contents"]
    assert "If you requested a fee waiver" in confirmation
    for empty_label in (
        "Website:",
        "Phone:",
        "Email:",
        "More information:",
        "For help,",
        "None",
        "$waiver_line",
        "$help_line",
    ):
        assert empty_label not in confirmation


def test_incomplete_template_configuration_falls_back_to_proxy_defaults():
    request = RequestFactory().get("/")
    config = {"submission_notifications": {"enabled": True, "templates": {"acceptance_subject": "Accepted"}}}
    assert submission_email_fields(request, fake_draft(), "illinois", config) == {}


def test_saved_callback_templates_do_not_repeat_submission_day_holiday_guidance():
    from efile.services.notification_email_html import render_notification_email

    timing = {
        "review": {
            "label": "1–2 days",
            "source_url": "https://court.example/timing",
            "closure_note": "Indigenous Peoples’ Day may add 1 day.",
        }
    }
    confirmation = render_notification_email(
        "email_confirmation_contents", "Submitted", {"tracker_url": "https://example.test"}, timing
    )
    callback = render_notification_email("neutral_contents", "Updated", {"tracker_url": "https://example.test"}, timing)
    assert "Indigenous Peoples’ Day may add 1 day." in confirmation
    assert "Indigenous Peoples’ Day" not in callback
    assert timing["review"]["closure_note"]


@pytest.mark.parametrize("email_format", ["html", "plain_text"])
@pytest.mark.parametrize(
    "court,phone",
    [
        ("adams", "217-277-2100"),
        ("champaign", "217-384-3725"),
        ("cumberland", "217-849-3601"),
        ("rockisland", "309-558-3538"),
        ("lake", "847-377-3380"),
        ("cook:cd1", "312-603-5030"),
        ("cook:dr1", "312-603-5030"),
        ("unknown", "833-411-1121"),
    ],
)
def test_verified_court_contact_in_all_email_events(email_format, court, phone):
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"].update(enabled=True, format=email_format)
    fields = submission_email_fields(RequestFactory().get("/"), fake_draft(court_code=court), "illinois", config)
    for field, body in fields.items():
        if field.endswith("_contents"):
            assert phone in body
            assert "833-411-1121" in body


@pytest.mark.parametrize("email_format", ["html", "plain_text"])
@pytest.mark.parametrize(
    "payment,document,expected",
    [
        ("WV", False, "Waiver requested"),
        ("CC", True, "Waiver requested"),
        ("CC", False, "No waiver request detected"),
        (None, False, "No waiver request detected"),
        ("EX", False, "No waiver request detected"),
    ],
)
def test_partner_conditional_copy_uses_only_submission_facts(email_format, payment, document, expected):
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    notifications = config["submission_notifications"]
    notifications.update(enabled=True, format=email_format)
    notifications["conditional_text"] = {
        "fee_note": {
            "when": "fee_waiver_requested",
            "then": "Waiver requested {{literal}} <test>",
            "otherwise": "No waiver request detected",
        }
    }
    for field in PROXY_EMAIL_FIELDS:
        notifications["templates"][field] = "Update $fee_note"
    with patch("efile.services.submission_notifications.has_waiver_document", return_value=document):
        fields = submission_email_fields(
            RequestFactory().get("/"), fake_draft(selected_payment_account_type=payment), "illinois", config
        )
    for field, body in fields.items():
        assert expected in body
        assert "{{literal}}" not in body
        if payment == "WV" or document:
            assert "%7B%7Bliteral%7D%7D" in body
            if email_format == "html" and field.endswith("_contents"):
                assert "&lt;test&gt;" in body


@pytest.mark.parametrize(
    "block",
    [
        {"when": "waiver_approved", "then": "Approved"},
        {"when": "fee_waiver_requested", "then": None},
        {"when": "fee_waiver_requested", "then": "Yes", "otherwise": False},
    ],
)
def test_invalid_conditional_config_is_rejected(block):
    from django.core.exceptions import ImproperlyConfigured

    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"].update(enabled=True, conditional_text={"fee_note": block})
    with pytest.raises(ImproperlyConfigured):
        submission_email_fields(RequestFactory().get("/"), fake_draft(), "illinois", config)


def test_conditional_false_branch_defaults_to_omission():
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    notifications = config["submission_notifications"]
    notifications.update(
        enabled=True,
        format="plain_text",
        conditional_text={"fee_note": {"when": "fee_waiver_requested", "then": "Requested"}},
    )
    notifications["templates"]["acceptance_contents"] = "Accepted$fee_note"
    assert (
        submission_email_fields(RequestFactory().get("/"), fake_draft(), "illinois", config)["acceptance_contents"]
        == "Accepted"
    )


def test_cook_pulaski_closure_appears_only_in_immediate_email():
    from datetime import datetime, timezone

    from efile.services.filing_timing import court_filing_timing

    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"].update(enabled=True, format="html")
    timing = court_filing_timing("illinois", "cook:cd1", config, now=datetime(2026, 3, 2, 15, tzinfo=timezone.utc))
    with patch("efile.services.filing_timing.court_filing_timing", return_value=timing):
        fields = submission_email_fields(
            RequestFactory().get("/"), fake_draft(court_code="cook:cd1"), "illinois", config
        )
    assert "Casimir Pulaski Day" in fields["email_confirmation_contents"]
    for event in ("acceptance_contents", "rejected_contents", "neutral_contents"):
        assert "Casimir Pulaski Day" not in fields[event]


@pytest.mark.parametrize("email_format", ["html", "plain_text"])
def test_illinois_delivery_values_are_escaped_for_the_transport(email_format):
    from django.template import Context, Engine

    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"].update(enabled=True, format=email_format)
    fields = submission_email_fields(
        RequestFactory().get("/"),
        fake_draft(
            court_code="winnebago", case_title="Jordan <script>bad</script> {{status}}", court_name="Test court"
        ),
        "illinois",
        config,
    )
    delivery = {
        "name": "Jordan <script>bad</script>",
        "court_name": "Test court",
        "case_title": "Test v. Example",
        "transaction_id": "filing-123",
        "envelope_id": "envelope-456",
        "message_text": "Clerk <b>message</b>",
        "status": "Returned",
    }
    # Exercise the second rendering pass with the same condition/filter syntax.
    engine = Engine(autoescape=False)
    for field, text in fields.items():
        if not field.endswith("_contents"):
            continue
        assert "$" not in text
        body = engine.from_string(text).render(Context(delivery, autoescape=False))
        assert "{{" not in body and "{%" not in body
        assert "Illinois Court Help" in body
        assert "833-411-1121" in body
        if email_format == "html":
            assert "<script>" not in body and "&lt;script&gt;" in body
            assert "<b>message</b>" not in body
        else:
            assert "Jordan <script>bad</script>" in body
        assert "%7B%7Bstatus%7D%7D" in body
        assert "Clerk <b>message</b>" not in body
    assert "$envelope_number" not in fields["acceptance_contents"]
    assert "Other filings in the same envelope may have a different status" in fields["acceptance_contents"]


@pytest.mark.parametrize("email_format", ["html", "plain_text"])
def test_illinois_local_help_excludes_email_and_never_uses_statewide_as_clerk(email_format):
    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"].update(enabled=True, format=email_format)
    config["court_specific_requirements"]["test"] = {
        "contact": {
            "name": "Test clerk <img src=x> {{name}}",
            "phone": "555-0100",
            "url": "https://example.test",
            "email": "omit@example.test",
        }
    }
    fields = submission_email_fields(RequestFactory().get("/"), fake_draft(court_code="test"), "illinois", config)
    for key, body in fields.items():
        if key.endswith("_contents"):
            assert "555-0100" in body and "833-411-1121" in body
            assert "omit@example.test" not in body
            assert "%7B%7Bname%7D%7D" in body
            if email_format == "html":
                assert "<img src=x>" not in body and "&lt;img src=x&gt;" in body


@pytest.mark.parametrize("placeholder", ["$envelope_number", "${envelope_number}"])
def test_envelope_number_is_not_available_to_callback_templates(placeholder):
    from django.core.exceptions import ImproperlyConfigured

    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = True
    config["submission_notifications"]["templates"]["acceptance_contents"] = "Envelope " + placeholder
    with pytest.raises(ImproperlyConfigured, match="only in submission confirmation"):
        submission_email_fields(RequestFactory().get("/"), fake_draft(), "illinois", config)


@pytest.mark.parametrize("field", ["acceptance_subject", "from_email"])
def test_delivery_placeholders_are_rejected_outside_email_bodies(field):
    from django.core.exceptions import ImproperlyConfigured

    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    config["submission_notifications"]["enabled"] = True
    config["submission_notifications"]["templates"][field] = "${filing_transaction}"
    with pytest.raises(ImproperlyConfigured, match="only in email bodies"):
        submission_email_fields(RequestFactory().get("/"), fake_draft(), "illinois", config)


@pytest.mark.parametrize("jurisdiction", config_loader.get_available_jurisdictions())
@pytest.mark.parametrize("status", ["Returned", "under-review", "future status"])
def test_current_email_templates_keep_their_copy_after_markdown_and_delivery(jurisdiction, status):
    from bs4 import BeautifulSoup
    from django.template import Context, Engine

    config = deepcopy(config_loader.load_jurisdiction_config(jurisdiction))
    notifications = config["submission_notifications"]
    notifications["enabled"] = True
    request = RequestFactory().get("/")
    draft = fake_draft(court_code="adams", selected_payment_account_type="WV")
    tracker = request.build_absolute_uri(reverse("submission_tracker", kwargs={"public_id": draft.public_id}))
    engine = Engine(autoescape=False)
    delivery = Context({"status": status, "transaction_id": "T-123", "envelope_id": "E-123"}, autoescape=False)
    notifications["format"] = "plain_text"
    plain = submission_email_fields(request, draft, jurisdiction, config)
    notifications["format"] = "html"
    fields = submission_email_fields(request, draft, jurisdiction, config)

    for field, value in fields.items():
        if not field.endswith("_contents"):
            assert value == plain[field]
            continue
        reference = engine.from_string(plain[field]).render(delivery)
        soup = BeautifulSoup(engine.from_string(value).render(delivery), "html.parser")
        body = soup.select_one("#filing-message")
        assert body is not None
        links = body.find_all("a", href=tracker)
        assert len(links) == 1
        if links[0].get_text() == "View filing status and next steps":
            links[0].replace_with(tracker)
        for listing in body.select("ul, ol"):
            start = int(str(listing.get("start", 1)))
            for number, item in enumerate(listing.find_all("li", recursive=False), start):
                item.insert(0, "• " if listing.name == "ul" else f"{number}. ")
        assert body.get_text(" ", strip=True).split() == reference.split()
        assert not any(delimiter in str(body) for delimiter in ("{{", "{%", "$tracker_url"))
        assert soup.h1 and soup.h1.get_text() == "Your filing update"


def test_email_markdown_uses_authored_structure_and_keeps_filing_values_literal():
    from bs4 import BeautifulSoup

    config = deepcopy(config_loader.load_jurisdiction_config("illinois"))
    template = (
        "**What’s next?**\n"
        "- Contact the clerk.$local_help_line\n"
        "- Read the [court guide](https://example.test/guide).\n"
        "$illinois_waiver_note\n\n"
        "1. Keep your *receipt*.\n"
        "2. Open [filing details](${tracker_url}).\n\n"
        "Filed$case_description. <b>Literal HTML</b> $$25\n"
        "[Unsupported link](ftp://example.test/)\n\n"
        "$tracker_url"
    )
    config["submission_notifications"]["templates"]["email_confirmation_contents"] = template
    title = "**Morgan** [notice](https://example.test/unexpected) <b>Taylor</b> {{status}}"
    fields = submission_email_fields(
        RequestFactory().get("/"),
        fake_draft(case_title=title, court_code="adams", selected_payment_account_type="WV"),
        "illinois",
        config,
    )
    body = BeautifulSoup(fields["email_confirmation_contents"], "html.parser").select_one("#filing-message")
    assert body is not None
    assert [tag.get_text() for tag in body.select("strong")] == ["What’s next?"]
    assert [tag.get_text() for tag in body.select("em")] == ["receipt"]
    assert len(body.select("ul > li")) == len(body.select("ol > li")) == 2
    assert "217-277-2100" in body.select("ul > li")[0].get_text()
    waiver = body.find(string=lambda text: text and "If you applied for a fee waiver" in text)
    assert waiver and not waiver.find_parent("li")
    tracker = f"http://testserver/submissions/{PUBLIC_ID}/"
    assert [a["href"] for a in body.select("a[href]")] == ["https://example.test/guide", tracker, tracker]
    assert title.replace("{{status}}", "%7B%7Bstatus%7D%7D") in body.get_text()
    assert "<b>Literal HTML</b> $25" in body.get_text()
    assert not body.select("b, img")


@pytest.mark.parametrize("value, items", [("", ["Keep"]), ("\nOptional note", ["Optional note", "Keep"])])
@pytest.mark.parametrize("marker, selector", [("-", "ul"), ("1.", "ol")])
def test_optional_list_item_keeps_its_marker_only_when_present(value, items, marker, selector):
    from bs4 import BeautifulSoup

    from efile.services.notification_email_html import render_notification_email

    template = f"Before\n{marker} $note\n{marker} Keep\n\nAfter"
    html = render_notification_email(
        "email_confirmation_contents", template, {"note": value, "tracker_url": "https://example.test/"}
    )
    soup = BeautifulSoup(html, "html.parser")
    assert [li.get_text() for li in soup.select(f"#filing-message > {selector} > li")] == items


@pytest.mark.parametrize(
    "show, expected",
    [(True, "<ul>\n<li>Read <strong>this</strong></li>\n</ul>"), (False, "<ol>\n<li>Wait</li>\n</ol>")],
)
def test_delivery_condition_owns_the_entire_markdown_block(show, expected):
    from django.template import Context, Engine

    from efile.services.notification_email_html import render_message_body

    template = "Before\n{% if count > 1 %}\n- Read **this**\n{% else %}\n1. Wait\n{% endif %}\nAfter"
    body = render_message_body(template, {"tracker_url": "https://example.test/"})
    rendered = Engine().from_string(body).render(Context({"count": 2 if show else 1}))
    assert rendered.split() == f"<p>Before</p> {expected} <p>After</p>".split()


def test_empty_or_escaped_fields_cannot_change_markdown_structure():
    from bs4 import BeautifulSoup

    from efile.services.notification_email_html import render_message_body

    tracker = "https://example.test/status/"
    template = (
        "**$empty**\nNext\n\n`$empty`\n\n- Contact\n  $help_line\n- Next\n\n"
        r"\$tracker_url and &#36;tracker_url and $envelope\_number. "
        "[Open $tracker_url](https://example.test/help) and $tracker_url"
    )
    html = render_message_body(
        template,
        {"tracker_url": tracker, "help_line": "\nCall the clerk.", "empty": "", "envelope_number": "delivery value"},
    )
    body = BeautifulSoup(html, "html.parser")
    assert not body.select("hr")
    assert body.code is not None and body.code.get_text() == ""
    assert [li.get_text(" ", strip=True) for li in body.select("ul > li")] == ["Contact Call the clerk.", "Next"]
    assert "$tracker_url and $tracker_url and $envelope_number." in body.get_text()
    assert [link.get("href") for link in body.select("a")] == ["https://example.test/help", tracker]
    assert not body.select("a a")


@pytest.mark.parametrize(
    "url,allowed",
    [
        ("https://example.test/help", True),
        ("mailto:help@example.test", True),
        ("tel:5550100", True),
        ("https:missing-host", False),
        ("/help", False),
        ("//example.test/help", False),
        ("tel:", False),
    ],
)
def test_email_markdown_links_need_a_destination(url, allowed):
    from bs4 import BeautifulSoup

    from efile.services.notification_email_html import render_message_body

    html = render_message_body(f"[Help]({url})", {"tracker_url": "https://example.test/status/"})
    assert bool(BeautifulSoup(html, "html.parser").select("a[href]")) is allowed


def test_smtp_body_renders_markdown_and_preserves_values_and_link_destinations():
    from efile.services.notification_email_html import render_message_body

    tracker = "https://example.test/status/"
    case = "**Morgan** [literal] & Taylor"
    template = (
        "## **What’s next?**\n\n- Read the *notice* for $case.\n"
        "  - Open [filing details](${tracker_url}).\n\n"
        "3. Keep your `receipt`.\n4. Read [the court guide](https://example.org/guide).\n\n"
        "Email <help@example.org> or open $tracker_url"
    )
    assert render_message_body(template, {"case": case, "tracker_url": tracker}, plain_text=True) == (
        f"What’s next?\n\n• Read the notice for {case}.\n  • Open filing details: {tracker}.\n\n"
        "3. Keep your receipt.\n4. Read the court guide: https://example.org/guide.\n\n"
        f"Email help@example.org or open {tracker}"
    )
