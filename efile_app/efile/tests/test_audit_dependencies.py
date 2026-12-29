import json

import pytest
from scripts.audit_dependencies import audit_status


def report(version="6.4.0", fixes=(), extra=()):
    finding = {"id": "GHSA-g75f-g53v-794x", "fix_versions": fixes}
    return json.dumps({"dependencies": [{"name": "bleach", "version": version, "vulns": [finding, *extra]}]})


def test_unpatched_unused_feature_warns(capsys):
    assert audit_status(1, report()) == 0
    assert "::warning::bleach 6.4.0 GHSA-g75f-g53v-794x" in capsys.readouterr().out


@pytest.mark.parametrize(
    "data",
    [
        report(version="6.4.1"),
        report(fixes=["6.4.1"]),
        report(extra=[{"id": "another-advisory", "fix_versions": []}]),
    ],
)
def test_exception_does_not_cover_other_findings_or_available_fixes(data):
    assert audit_status(1, data) == 1


def test_preserve_audit_errors():
    assert audit_status(1, '{"dependencies": []}') == 1
    assert audit_status(2, report()) == 2
    with pytest.raises(json.JSONDecodeError):
        audit_status(1, "")
