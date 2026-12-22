from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".github" / "bump_version.py"

spec = importlib.util.spec_from_file_location("bump_version", MODULE_PATH)
bump_version = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(bump_version)


def test_infer_bump_uses_flat_towncrier_fragment_types(tmp_path):
    changelog_dir = tmp_path / "changelog.d"
    changelog_dir.mkdir()
    (changelog_dir / "feature.added.md").write_text("Add a feature.\n")

    bump = bump_version.infer_bump(changelog_dir)

    assert bump == "minor"


def test_infer_bump_uses_breaking_fragment_precedence(tmp_path):
    changelog_dir = tmp_path / "changelog.d"
    changelog_dir.mkdir()
    (changelog_dir / "bugfix.fixed.md").write_text("Fix a bug.\n")
    (changelog_dir / "api.breaking.md").write_text("Break an API.\n")

    bump = bump_version.infer_bump(changelog_dir)

    assert bump == "major"


def test_infer_bump_rejects_fragments_towncrier_would_ignore(tmp_path):
    changelog_dir = tmp_path / "changelog.d"
    nested_dir = changelog_dir / "added"
    nested_dir.mkdir(parents=True)
    (nested_dir / "feature.md").write_text("Add a feature.\n")

    with pytest.raises(SystemExit):
        bump_version.infer_bump(changelog_dir)


def test_get_current_version_prefers_highest_seen_version(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nversion = "3.4.1"\n')
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "## [3.4.1] - 2026-04-13\n\n"
        "### Changed\n\n"
        "- Current change.\n\n"
        "## [3.4.2] - 2026-04-12\n\n"
        "### Changed\n\n"
        "- Prior release.\n"
    )

    current = bump_version.get_current_version(pyproject, changelog, tmp_path)

    assert current == "3.4.2"


def test_get_current_version_uses_git_tags_when_available(tmp_path, monkeypatch):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nversion = "3.4.1"\n')
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("## [3.4.1] - 2026-04-13\n")

    monkeypatch.setattr(
        bump_version,
        "get_git_tag_versions",
        lambda _repo_root: ["3.4.3"],
    )

    current = bump_version.get_current_version(pyproject, changelog, tmp_path)

    assert current == "3.4.3"


def test_update_file_replaces_stale_version_field(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nversion = "3.4.1"\n')

    bump_version.update_file(pyproject, "3.4.3")

    assert 'version = "3.4.3"' in pyproject.read_text()


def test_sync_bundle_versions_rewrites_bundle_identity(tmp_path):
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(
        json.dumps(
            {
                "bundle_version": "4.0.0",
                "policyengine_version": "4.0.0",
                "packages": {
                    "policyengine": {
                        "name": "policyengine",
                        "version": "4.0.0",
                    }
                },
                "data_releases": {
                    "uk": {
                        "bundle_id": "uk-4.0.0",
                        "policyengine_version": "4.0.0",
                    }
                },
            }
        )
        + "\n"
    )

    bump_version.sync_bundle_versions(bundle_path, "4.3.2")

    bundle = json.loads(bundle_path.read_text())
    assert bundle["bundle_version"] == "4.3.2"
    assert bundle["policyengine_version"] == "4.3.2"
    assert bundle["packages"]["policyengine"]["version"] == "4.3.2"
    assert bundle["data_releases"]["uk"]["bundle_id"] == "uk-4.3.2"
    assert bundle["data_releases"]["uk"]["policyengine_version"] == "4.3.2"


def test_sync_bundle_versions_fails_when_required_field_missing(tmp_path):
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(
        json.dumps(
            {
                "bundle_version": "4.0.0",
                "policyengine_version": "4.0.0",
            }
        )
        + "\n"
    )
    original = bundle_path.read_text()

    with pytest.raises(SystemExit):
        bump_version.sync_bundle_versions(bundle_path, "4.3.2")

    assert bundle_path.read_text() == original


def _release_checkout(tmp_path, pyproject_version, fragment_name):
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nversion = "{pyproject_version}"\n'
    )
    (tmp_path / "CHANGELOG.md").write_text(f"## [{pyproject_version}] - 2026-12-21\n")
    changelog_dir = tmp_path / "changelog.d"
    changelog_dir.mkdir()
    (changelog_dir / fragment_name).write_text("Pin policyengine-us 2.177.3.\n")
    return tmp_path


def _bump_checkout(checkout, monkeypatch):
    # ``main`` finds the checkout from the script's own path.
    monkeypatch.setattr(
        bump_version, "__file__", str(checkout / ".github" / "bump_version.py")
    )
    bump_version.main()


def test_a_release_branch_versions_within_its_own_series(tmp_path, monkeypatch):
    # The repository's tags include main's newer series; a release branch
    # cut from 6.28.9 must publish 6.28.10, not 6.30.1.
    checkout = _release_checkout(tmp_path, "6.28.9", "us-pin.changed.md")
    monkeypatch.setattr(
        bump_version,
        "get_git_tag_versions",
        lambda _repo_root: ["6.28.8", "6.28.9", "6.29.0", "6.30.0"],
    )
    monkeypatch.setenv("POLICYENGINE_RELEASE_SERIES", "6.28")

    _bump_checkout(checkout, monkeypatch)

    assert 'version = "6.28.10"' in (checkout / "pyproject.toml").read_text()


def test_without_a_release_series_the_highest_tag_still_wins(tmp_path, monkeypatch):
    checkout = _release_checkout(tmp_path, "6.28.9", "us-pin.changed.md")
    monkeypatch.setattr(
        bump_version,
        "get_git_tag_versions",
        lambda _repo_root: ["6.28.9", "6.30.0"],
    )
    monkeypatch.delenv("POLICYENGINE_RELEASE_SERIES", raising=False)

    _bump_checkout(checkout, monkeypatch)

    assert 'version = "6.30.1"' in (checkout / "pyproject.toml").read_text()


@pytest.mark.parametrize("fragment_name", ["feature.added.md", "api.breaking.md"])
def test_a_release_branch_refuses_to_leave_its_series(
    tmp_path, monkeypatch, fragment_name
):
    # A minor or major bump would take a version main has already published.
    checkout = _release_checkout(tmp_path, "6.28.9", fragment_name)
    monkeypatch.setattr(
        bump_version, "get_git_tag_versions", lambda _repo_root: ["6.30.0"]
    )
    monkeypatch.setenv("POLICYENGINE_RELEASE_SERIES", "6.28")

    with pytest.raises(SystemExit):
        _bump_checkout(checkout, monkeypatch)

    assert 'version = "6.28.9"' in (checkout / "pyproject.toml").read_text()


def test_a_release_series_must_hold_the_checkouts_own_version(tmp_path, monkeypatch):
    checkout = _release_checkout(tmp_path, "6.30.0", "us-pin.changed.md")
    monkeypatch.setattr(
        bump_version, "get_git_tag_versions", lambda _repo_root: ["6.28.9"]
    )
    monkeypatch.setenv("POLICYENGINE_RELEASE_SERIES", "6.28")

    with pytest.raises(SystemExit):
        _bump_checkout(checkout, monkeypatch)

    assert 'version = "6.30.0"' in (checkout / "pyproject.toml").read_text()


@pytest.mark.parametrize("series_text", ["6", "6.28.9", "six.28"])
def test_a_malformed_release_series_is_refused(tmp_path, monkeypatch, series_text):
    checkout = _release_checkout(tmp_path, "6.28.9", "us-pin.changed.md")
    monkeypatch.setattr(bump_version, "get_git_tag_versions", lambda _repo_root: [])
    monkeypatch.setenv("POLICYENGINE_RELEASE_SERIES", series_text)

    with pytest.raises(SystemExit):
        _bump_checkout(checkout, monkeypatch)

    assert 'version = "6.28.9"' in (checkout / "pyproject.toml").read_text()
