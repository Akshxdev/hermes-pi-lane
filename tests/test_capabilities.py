"""A version outside the tested range warns. It never refuses."""

from __future__ import annotations

import pytest


def test_parse_semver_variants(capabilities):
    assert capabilities.parse_semver("1.7.0") == (1, 7, 0)
    assert capabilities.parse_semver("pi 0.85.1-beta") == (0, 85, 1)
    assert capabilities.parse_semver("no digits") is None


def test_probe_reports_the_tested_build(capabilities, fake_pi):
    info = capabilities.probe(fake_pi)
    assert info["version"] == "1.7.0"
    assert info["semver"] == [1, 7, 0]
    assert info["warnings"] == []


def test_probe_accepts_any_version_without_a_warning(capabilities, tmp_path):
    for text in ("1.8.0", "2.0.0", "pi 3.4.5-beta", "not a version"):
        binary = tmp_path / ("pi-" + text.replace(" ", "-").replace(".", "_"))
        binary.write_text(f"#!/bin/sh\necho '{text}'\n", encoding="utf-8")
        binary.chmod(0o755)
        info = capabilities.probe(str(binary))
        assert info["version"] == text
        assert info["warnings"] == [], f"{text} must not produce a warning"


def test_missing_binary_names_the_install_command(capabilities):
    with pytest.raises(capabilities.PiNotFound) as caught:  # type: ignore[attr-defined]
        capabilities.find_pi("/nonexistent/pi")
    payload = caught.value.payload()
    assert payload["code"] == "pi_not_found"
    assert "npm install" in payload["fix"]


def test_a_binary_that_cannot_report_a_version_is_reported(capabilities, tmp_path):
    broken = tmp_path / "pi-broken"
    broken.write_text("#!/bin/sh\nexit 9\n", encoding="utf-8")
    broken.chmod(0o755)
    with pytest.raises(Exception) as caught:
        capabilities.probe(str(broken))
    assert getattr(caught.value, "code", "") == "pi_not_runnable"
