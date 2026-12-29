"""Run pip-audit with version-specific exceptions for unused features without fixes."""

import json
import subprocess

# Revisit before enabling email parsing or using ImageMath. A published fix
# or any other affected version must block CI, even for these advisory IDs.
UNUSED_FEATURES = {
    ("bleach", "6.4.0", "GHSA-g75f-g53v-794x"): "ui_text explicitly sets parse_email=False",
    ("pillow", "13.0.0", "CVE-2026-137940"): "LITEfile does not use PIL.ImageMath",
}


def audit_status(returncode: int, report: str) -> int:
    if returncode not in (0, 1):
        return returncode

    found = False
    blocked = False
    for package in json.loads(report)["dependencies"]:
        name = package["name"]
        if "skip_reason" in package:
            print(f"Skipped {name} ({package['skip_reason']})")
            continue
        for finding in package["vulns"]:
            found = True
            key = (name, package["version"], finding["id"])
            label = " ".join(key)
            fixes = finding["fix_versions"]
            if key in UNUSED_FEATURES and fixes == []:
                print(f"::warning::{label} has no published fix. {UNUSED_FEATURES[key]}.")
            else:
                print(f"::error::{label} — fix versions {fixes}")
                blocked = True

    # Never turn a failed invocation with no findings into a pass.
    return int(blocked) if found else returncode


if __name__ == "__main__":
    result = subprocess.run(
        ["pip-audit", "--local", "--skip-editable", "--format=json"],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    raise SystemExit(audit_status(result.returncode, result.stdout))
