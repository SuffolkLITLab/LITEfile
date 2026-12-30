"""Opt-in browser regression: ATTACHMENT_GROUP_BROWSER_TESTS=1 uv run pytest -s efile/tests/test_attachment_browser.py."""

import json
import os
import subprocess

import pytest
from django.conf import settings

from efile.tests.test_document_prep import document_draft
from efile.tests.test_filing_groups import grouped

__all__ = ["document_draft", "grouped"]


@pytest.mark.integration
@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(not os.getenv("ATTACHMENT_GROUP_BROWSER_TESTS"), reason="Opt-in: requires Chromium")
@pytest.mark.parametrize("document_count", [2, 6])
def test_attachment_choices_and_parent_code_changes(live_server, client, grouped, tmp_path, document_count):
    draft, lead, child = grouped
    if document_count == 2:
        original = "Jordan_Taylor_Petition_for_Relief_Completed12.29.2026.pdf"
        suggestion = "Jordan Taylor Petition for Relief.pdf"
    else:
        original = "Copy of Scan_20261229_143022_000000001_PRINT_READY (1).pdf"
        suggestion = "Petition.pdf"
    lead.filing_type_name = "Petition"
    lead.name = lead.original_filename = original
    lead.save()
    child.attached_to = None
    child.filing_component_code = "332"
    child.courtesy_copy_email = "test@example.org"
    child.save()
    for index in range(document_count - 2):
        extra = type(child).objects.get(pk=child.pk)
        extra.pk = None
        extra.sort_order = index + 1
        extra.name = f"Additional PDF {index + 1}"
        extra.save()
    config = tmp_path / "attachment-browser.json"
    config.write_text(
        json.dumps(
            {
                "baseUrl": live_server.url,
                "documentCount": document_count,
                "cookieName": settings.SESSION_COOKIE_NAME,
                "cookie": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "draft": draft.pk,
                "lead": lead.pk,
                "original": original,
                "suggestion": suggestion,
                "child": child.pk,
            }
        )
    )
    result = subprocess.run(
        ["node", "tests/attachment-groups-browser.js", str(config)],
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    child.refresh_from_db()
    lead.refresh_from_db()
    assert lead.name == "Renamed lead"
    assert lead.original_filename == original
    assert child.attached_to_id == lead.pk
    assert child.filing_type_code == lead.filing_type_code == "exhibit"
    assert child.filing_component_code == "331"
    assert not child.courtesy_copy_email
