"""Feedback stays in place after submission and on the court status screen."""

import json
import os
import shutil
import subprocess
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core import signing
from django.urls import reverse

from efile.models import FilingDraft, UserFeedback
from efile.tests.test_document_extractions import authorize
from efile.tests.test_filing_history import accepted_detail
from efile.views.feedback import new_feedback_form


@pytest.mark.integration
@pytest.mark.django_db(transaction=True)
def test_inline_feedback_browser(live_server, client, django_user_model, tmp_path):
    if not shutil.which("node") or not (settings.BASE_DIR / "node_modules/@playwright/test").exists():
        pytest.skip("Install the browser test dependencies to run the feedback browser check.")

    user = django_user_model.objects.create_user(username="inline-feedback-browser", tyler_jurisdiction="illinois")
    draft = FilingDraft.objects.create(
        user=user,
        jurisdiction="illinois",
        workflow_version=2,
        status="submitted",
        court_code="kane",
        court_name="Example court",
        submission_response={"envelope_id": "synthetic-envelope", "filing_ids": ["filing-1"]},
    )
    authorize(client, draft)
    with patch.object(signing.TimestampSigner, "timestamp", return_value=signing.b62_encode(1)):
        expired = new_feedback_form(user, "illinois", "filing_confirmation").initial["token"]
    config = tmp_path / "feedback.json"
    config.write_text(
        json.dumps(
            {
                "baseUrl": live_server.url,
                "cookie": client.cookies["sessionid"].value,
                "expired": expired,
                "confirmation": reverse("filing_confirmation", args=["illinois"]) + f"?draft={draft.pk}",
                "detail": reverse("filing_detail", args=["illinois", "kane", "filing-1"]),
                "about": reverse("jurisdiction_about", args=["illinois"]),
                "evidence": os.getenv("FEEDBACK_EVIDENCE_DIR", str(tmp_path / "evidence")),
            }
        )
    )
    with (
        patch("efile.views.my_cases.fetch_filing_detail", return_value=accepted_detail()),
        patch("efile.views.my_cases.court_names", return_value={"kane": "Example court"}),
    ):
        result = subprocess.run(
            ["node", "tests/feedback-browser.js", str(config)],
            cwd=settings.BASE_DIR,
            capture_output=True,
            text=True,
            timeout=120,
        )
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(UserFeedback.objects.order_by("pk").values_list("page", "rating", "comment")) == [
        ("filing_confirmation", 4, "Synthetic feedback: clear next steps."),
        ("filing_detail", 5, ""),
        ("jurisdiction_about", 3, "Synthetic footer feedback."),
    ]
    draft.refresh_from_db()
    assert draft.status == "submitted"
    assert draft.submission_response["envelope_id"] == "synthetic-envelope"
