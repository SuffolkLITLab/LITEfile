"""Feedback stays optional, account-owned, CSRF protected and staff-scoped."""

import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core import signing
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from efile.models import FilingDraft, StaffAudit, StaffRoleGrant, UserFeedback
from efile.services.privacy import create_request, preview
from efile.views.feedback import SIGNING_SALT

pytestmark = pytest.mark.django_db


@pytest.fixture
def user(django_user_model, client):
    user = django_user_model.objects.create_user(username="feedback-user", tyler_jurisdiction="illinois")
    client.force_login(user)
    return user


def feedback_url(jurisdiction="illinois"):
    return reverse("feedback", args=[jurisdiction])


def form_data(client, **overrides):
    response = client.get(feedback_url() + "?source=upload_documents")
    return {
        "token": response.context["form"]["token"].value(),
        "rating": 4,
        "comment": "Easy to use",
        **overrides,
    }


def staff_client(user):
    client = Client()
    device = TOTPDevice.objects.create(user=user, name="Feedback test")
    client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
    session = client.session
    session["otp_device_id"] = device.persistent_id
    session["staff_verified_at"] = timezone.now().timestamp()
    session.save()
    return client


def test_optional_form_submission_and_duplicate_refresh(client, user):
    response = client.get(feedback_url() + "?source=upload_documents")
    assert "page" not in response.context["form"].fields
    receipt = signing.loads(response.context["form"]["token"].value(), salt=SIGNING_SALT)
    assert receipt["page"] == "upload_documents"
    assert "no-store" in response["Cache-Control"]
    data = form_data(client)
    for _ in range(2):
        response = client.post(feedback_url(), data)
        assert response.status_code == 302
    assert UserFeedback.objects.count() == 1
    entry = UserFeedback.objects.get()
    assert (entry.user, entry.jurisdiction, entry.rating, entry.page) == (user, "illinois", 4, "upload_documents")
    assert "Thank you for your feedback" in client.get(response.url).content.decode()
    assert not user.filing_drafts.exists()


@pytest.mark.parametrize(
    "changes",
    [{"rating": 0}, {"rating": 6}, {"comment": "x" * 2001}, {"token": "tampered"}],
)
def test_validation_rejects_invalid_data_without_saving(client, user, changes):
    response = client.post(feedback_url(), form_data(client, **changes))
    assert response.status_code in {200, 400}
    assert not UserFeedback.objects.exists()
    assert response.context["form"].errors


def test_authentication_scope_csrf_and_replay_by_another_account(client, user, django_user_model):
    data = form_data(client)
    assert client.get(feedback_url("vermont")).status_code == 302  # Middleware ends a cross-jurisdiction session.
    assert client.get(feedback_url("made-up")).status_code == 404
    protected = Client(enforce_csrf_checks=True)
    protected.force_login(user)
    assert protected.post(feedback_url(), data).status_code == 403
    client.logout()
    assert client.get(feedback_url()).status_code == 302
    second = django_user_model.objects.create_user(username="second", tyler_jurisdiction="illinois")
    client.force_login(second)
    assert client.post(feedback_url(), data).status_code == 400
    assert not UserFeedback.objects.exists()


def test_rate_limit_preserves_comment_but_allows_duplicate_receipt(client, user):
    first = form_data(client)
    client.post(feedback_url(), first)
    for _ in range(4):
        client.post(feedback_url(), form_data(client))
    response = client.post(feedback_url(), form_data(client, comment="Please preserve this"))
    assert response.status_code == 429
    assert response.context["form"]["comment"].value() == "Please preserve this"
    assert client.post(feedback_url(), first).status_code == 302
    UserFeedback.objects.update(created_at=timezone.now() - timedelta(hours=2))
    assert client.post(feedback_url(), form_data(client)).status_code == 302


@pytest.mark.parametrize("already_sent", [False, True])
def test_expired_feedback_preserves_answers_and_receipt_for_retry(client, user, already_sent):
    data = form_data(client, comment="Please keep my feedback", rating=2)
    receipt = signing.loads(data["token"], salt=SIGNING_SALT)
    if already_sent:
        assert client.post(feedback_url(), data).status_code == 302
    old_timestamp = signing.b62_encode(int(timezone.now().timestamp()) - 90000)
    with patch.object(signing.TimestampSigner, "timestamp", return_value=old_timestamp):
        data["token"] = signing.dumps(receipt, salt=SIGNING_SALT)
    response = client.post(feedback_url(), data)
    assert response.status_code == 400
    assert UserFeedback.objects.count() == int(already_sent)
    form = response.context["form"]
    assert form["comment"].value() == data["comment"]
    assert form["rating"].value() == "2"
    assert "page" not in form.fields
    data["token"] = form["token"].value()
    assert signing.loads(data["token"], salt=SIGNING_SALT, max_age=86400) == receipt
    for _ in range(2):
        assert client.post(feedback_url(), data).status_code == 302
    assert UserFeedback.objects.count() == 1
    assert UserFeedback.objects.get().comment == "Please keep my feedback"
    assert UserFeedback.objects.get().page == "upload_documents"


def test_invalid_feedback_receipt_refreshes_without_saving_or_reusing_another_account(client, user, django_user_model):
    other = django_user_model.objects.create_user(username="other-feedback", tyler_jurisdiction="illinois")
    foreign_receipt = {"user": other.pk, "jurisdiction": "illinois", "nonce": str(uuid.uuid4())}
    data = form_data(client, token=signing.dumps(foreign_receipt, salt=SIGNING_SALT))
    response = client.post(feedback_url(), data)
    assert response.status_code == 400
    assert not UserFeedback.objects.exists()
    data["token"] = response.context["form"]["token"].value()
    new_receipt = signing.loads(data["token"], salt=SIGNING_SALT)
    assert new_receipt["user"] == user.pk
    assert new_receipt["nonce"] != foreign_receipt["nonce"]
    assert client.post(feedback_url(), data).status_code == 302
    assert UserFeedback.objects.get().user == user


def test_staff_inbox_scopes_escapes_and_marks_reviewed_once(user, django_user_model):
    entry = UserFeedback.objects.create(
        user=user, jurisdiction="illinois", token=uuid.uuid4(), rating=2, comment="<script>alert(1)</script>"
    )
    foreign_user = django_user_model.objects.create_user(username="vermont", tyler_jurisdiction="vermont")
    foreign = UserFeedback.objects.create(
        user=foreign_user, jurisdiction="vermont", token=uuid.uuid4(), rating=5, comment="PRIVATE VERMONT"
    )
    staff = django_user_model.objects.create_user(username="feedback-staff", is_staff=True)
    StaffRoleGrant.objects.create(user=staff, jurisdiction="illinois", role="accounts")
    url = reverse("litefile_staff:feedback")
    client = staff_client(staff)
    response = client.get(url)
    assert response.status_code == 200
    assert "PRIVATE VERMONT" not in response.content.decode()
    assert "&lt;script&gt;" in response.content.decode()
    assert "<script>alert" not in response.content.decode()
    assert client.post(url, {"feedback_id": foreign.pk}).status_code == 404
    assert client.post(url, {"feedback_id": "invalid"}).status_code == 400
    for _ in range(2):
        assert client.post(url, {"feedback_id": entry.pk}).status_code == 302
    entry.refresh_from_db()
    assert entry.reviewed_by == staff and entry.reviewed_at
    assert StaffAudit.objects.filter(action="feedback_review").count() == 1
    assert client.get(url).context["feedback"].paginator.count == 0
    assert client.get(url + "?status=all").context["feedback"].paginator.count == 1
    grant = staff.staff_roles.get()
    grant.role = "analytics"
    grant.save()
    assert client.get(url).status_code == 403
    assert client.post(url, {"feedback_id": entry.pk}).status_code == 403


def test_account_deletion_includes_feedback_but_filing_deletion_does_not(user, django_user_model):
    UserFeedback.objects.create(user=user, jurisdiction="illinois", token=uuid.uuid4(), rating=5)
    staff = django_user_model.objects.create_user(username="privacy-staff", is_staff=True)
    StaffRoleGrant.objects.create(user=staff, jurisdiction="illinois", role="accounts")
    request = create_request(staff, user, account_wide=True)
    assert preview(request)["counts"]["feedback"] == 1
    draft = FilingDraft.objects.create(user=user, jurisdiction="illinois")
    draft.delete()
    assert UserFeedback.objects.count() == 1
    user.delete()
    assert not UserFeedback.objects.exists()


def test_launch_page_is_signed_and_posted_page_cannot_replace_it(client, user):
    data = form_data(client, page="case_review")
    response = client.post(feedback_url(), data, HTTP_ACCEPT="application/json")
    assert response.json() == {"success": True}
    assert UserFeedback.objects.get().page == "upload_documents"


def test_unknown_launch_page_does_not_collect_a_url(client, user):
    response = client.get(feedback_url(), {"source": "https://example.com/private-case"})
    receipt = signing.loads(response.context["form"]["token"].value(), salt=SIGNING_SALT)
    assert receipt["page"] == "general"


def test_inline_errors_preserve_answers_and_allow_retry(client, user):
    data = form_data(client, rating=6, comment="Keep this comment")
    response = client.post(feedback_url(), data, HTTP_ACCEPT="application/json")
    assert response.status_code == 400
    assert response.json()["success"] is False
    assert "Keep this comment" in response.json()["form_html"]
    assert not UserFeedback.objects.exists()
    data["rating"] = 3
    for _ in range(2):
        assert client.post(feedback_url(), data, HTTP_ACCEPT="application/json").json() == {"success": True}
    assert UserFeedback.objects.count() == 1


def test_confirmation_feedback_is_below_main_actions_and_does_not_change_filing(client, user):
    from efile.tests.test_document_extractions import authorize

    draft = FilingDraft.objects.create(
        user=user,
        jurisdiction="illinois",
        status="submitted",
        workflow_version=2,
        submission_response={"envelope_id": "synthetic-envelope"},
    )
    authorize(client, draft)
    response = client.get(reverse("filing_confirmation", args=["illinois"]) + f"?draft={draft.pk}")
    assert response.status_code == 200
    page = response.content.decode()
    assert page.index("confirmation-actions") < page.index("data-inline-feedback")
    assert "Give feedback (opens a new tab)" in page
    assert 'name="page"' not in page
    from bs4 import BeautifulSoup

    token_field = BeautifulSoup(page, "html.parser").select_one('[data-feedback-form] [name="token"]')
    assert token_field is not None
    token = token_field["value"]
    assert signing.loads(token, salt=SIGNING_SALT)["page"] == "filing_confirmation"
    assert client.post(
        feedback_url(), {"token": token, "rating": 5, "comment": "Clear"}, HTTP_ACCEPT="application/json"
    ).json()["success"]
    draft.refresh_from_db()
    assert draft.status == "submitted" and draft.submission_response == {"envelope_id": "synthetic-envelope"}
    assert UserFeedback.objects.get().page == "filing_confirmation"
