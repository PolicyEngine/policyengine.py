"""The release branch's copy of ``push.yaml`` publishes in its own series.

``release/6.28.x`` starts from the 6.28.9 tag and publishes 6.28 patch
releases, the first on policyengine-us 2.177.3, beside main's newer releases.
A merge into the branch runs the same jobs as a merge into main, except that:

- the version stays in the branch's own major.minor series, since the highest
  tag in the repository is main's;
- documentation is deployed, and consumers are notified, only from main;
- the GitHub release is not marked as the latest.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE_BRANCH = "release/6.28.x"


def _workflow() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/push.yaml").read_text())


def _pyproject_series() -> str:
    version = re.search(
        r'^version = "(\d+)\.(\d+)\.\d+"',
        (ROOT / "pyproject.toml").read_text(),
        re.MULTILINE,
    )
    return f"{version.group(1)}.{version.group(2)}"


def test_pushes_to_the_release_branch_run_the_release_workflow():
    workflow = _workflow()
    # PyYAML reads the bare key ``on`` as True.
    triggers = workflow.get("on", workflow.get(True))

    assert RELEASE_BRANCH in triggers["push"]["branches"]


def test_the_release_branch_versions_within_its_own_series():
    versioning = _workflow()["jobs"]["Versioning"]
    build_changelog = next(
        step for step in versioning["steps"] if "make changelog" in step.get("run", "")
    )

    assert "github.ref_name == 'main'" not in versioning["if"]
    assert build_changelog.get("env", {}).get("POLICYENGINE_RELEASE_SERIES") == (
        "${{ github.ref_name == '"
        + RELEASE_BRANCH
        + "' && '"
        + _pyproject_series()
        + "' || '' }}"
    )


def test_only_main_deploys_docs_and_notifies_consumers():
    jobs = _workflow()["jobs"]

    assert jobs["Docs"]["if"].startswith("github.ref_name == 'main' && ")
    assert jobs["NotifyConsumers"]["if"] == "github.ref_name == 'main'"


def test_only_mains_github_release_is_marked_latest():
    publish = _workflow()["jobs"]["Publish"]
    release_step = next(
        step for step in publish["steps"] if step.get("name") == "Create GitHub Release"
    )
    command = release_step["run"]

    assert "--latest=${{ github.ref_name == 'main' }}" in command
    assert "--latest \\" not in command
    assert "blob/${{ github.ref_name }}/CHANGELOG.md" in command


def test_the_github_release_refuses_to_tag_a_commit_it_did_not_publish():
    # ``publish-git-tag.sh`` ignores a failed tag push. Without
    # ``--verify-tag``, ``gh release create`` would then create the tag on the
    # default branch's newest commit, not on the release branch's.
    publish = _workflow()["jobs"]["Publish"]
    release_step = next(
        step for step in publish["steps"] if step.get("name") == "Create GitHub Release"
    )

    assert "--verify-tag" in release_step["run"]
