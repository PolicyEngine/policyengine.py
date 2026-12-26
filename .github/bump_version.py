"""Infer semver bump from towncrier fragment types and update version."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SEMVER_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
# A release branch sets this to its major.minor series, such as "6.25", so its
# versions stay in that series: the repository's highest tags are main's.
RELEASE_SERIES_VARIABLE = "POLICYENGINE_RELEASE_SERIES"


def parse_version(version: str) -> tuple[int, int, int]:
    match = SEMVER_PATTERN.match(version)
    if not match:
        raise ValueError(f"Invalid semver: {version}")
    return tuple(int(part) for part in match.groups())


def get_pyproject_version(pyproject_path: Path) -> str:
    text = pyproject_path.read_text()
    match = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"', text, re.MULTILINE)
    if not match:
        print(
            "Could not find version in pyproject.toml",
            file=sys.stderr,
        )
        sys.exit(1)
    return match.group(1)


def get_changelog_versions(changelog_path: Path) -> list[str]:
    if not changelog_path.exists():
        return []
    return re.findall(
        r"^## \[(\d+\.\d+\.\d+)\]", changelog_path.read_text(), re.MULTILINE
    )


def get_git_tag_versions(repo_root: Path) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "tag"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return []

    versions = []
    for tag in result.stdout.splitlines():
        normalized = tag.removeprefix("v").strip()
        if SEMVER_PATTERN.match(normalized):
            versions.append(normalized)
    return versions


def get_release_series() -> tuple[int, int] | None:
    """Read the release branch's major.minor series, or None on main."""
    value = os.environ.get(RELEASE_SERIES_VARIABLE, "").strip()
    if not value:
        return None
    match = re.fullmatch(r"(\d+)\.(\d+)", value)
    if not match:
        print(
            f"{RELEASE_SERIES_VARIABLE} must be a major.minor series such as "
            f"6.25, not {value!r}",
            file=sys.stderr,
        )
        sys.exit(1)
    return int(match.group(1)), int(match.group(2))


def get_current_version(
    pyproject_path: Path,
    changelog_path: Path,
    repo_root: Path,
    series: tuple[int, int] | None = None,
) -> str:
    pyproject_version = get_pyproject_version(pyproject_path)
    candidates = [pyproject_version]
    candidates.extend(get_changelog_versions(changelog_path))
    candidates.extend(get_git_tag_versions(repo_root))
    if series is not None:
        if parse_version(pyproject_version)[:2] != series:
            print(
                f"pyproject.toml's version {pyproject_version} is outside the "
                f"release series {series[0]}.{series[1]}",
                file=sys.stderr,
            )
            sys.exit(1)
        candidates = [
            candidate
            for candidate in candidates
            if parse_version(candidate)[:2] == series
        ]
    return max(candidates, key=parse_version)


def infer_bump(changelog_dir: Path) -> str:
    fragments = [
        f for f in changelog_dir.iterdir() if f.is_file() and f.name != ".gitkeep"
    ]
    if not fragments:
        print("No changelog fragments found", file=sys.stderr)
        sys.exit(1)

    categories = {f.suffix.lstrip(".") for f in fragments}
    for f in fragments:
        parts = f.stem.split(".")
        if len(parts) >= 2:
            categories.add(parts[-1])

    if "breaking" in categories:
        return "major"
    if "added" in categories or "removed" in categories:
        return "minor"
    return "patch"


def bump_version(version: str, bump: str) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    if bump == "major":
        return f"{major + 1}.0.0"
    elif bump == "minor":
        return f"{major}.{minor + 1}.0"
    else:
        return f"{major}.{minor}.{patch + 1}"


def update_file(path: Path, new_version: str):
    text = path.read_text()
    updated, replacements = re.subn(
        r'(^version\s*=\s*")(\d+\.\d+\.\d+)(")',
        rf"\g<1>{new_version}\g<3>",
        text,
        flags=re.MULTILINE,
    )
    if replacements == 0:
        print(
            f"Could not update version in {path}",
            file=sys.stderr,
        )
        sys.exit(1)
    if updated != text:
        path.write_text(updated)
        print(f"  Updated {path}")


def sync_bundle_versions(bundle_path: Path, new_version: str):
    if not bundle_path.exists():
        return
    bundle = json.loads(bundle_path.read_text())
    required = ["bundle_version", "policyengine_version", "packages"]
    missing = [field for field in required if field not in bundle]
    if missing:
        print(
            f"Could not update {bundle_path}: missing fields {', '.join(missing)}",
            file=sys.stderr,
        )
        sys.exit(1)
    bundle["bundle_version"] = new_version
    bundle["policyengine_version"] = new_version
    try:
        bundle["packages"]["policyengine"]["version"] = new_version
    except KeyError:
        print(
            f"Could not update {bundle_path}: missing packages.policyengine.version",
            file=sys.stderr,
        )
        sys.exit(1)
    for country_id, data_release in bundle.get("data_releases", {}).items():
        if isinstance(data_release, dict):
            data_release["policyengine_version"] = new_version
            data_release["bundle_id"] = f"{country_id}-{new_version}"
    bundle_path.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n")
    print(f"  Updated {bundle_path}")


def main():
    root = Path(__file__).resolve().parent.parent
    pyproject = root / "pyproject.toml"
    changelog = root / "CHANGELOG.md"
    changelog_dir = root / "changelog.d"
    bundle_path = root / "src" / "policyengine" / "data" / "bundle" / "manifest.json"

    series = get_release_series()
    current = get_current_version(pyproject, changelog, root, series)
    bump = infer_bump(changelog_dir)
    if series is not None and bump != "patch":
        # A minor or major version in this series is one main has published.
        print(
            f"The {series[0]}.{series[1]} release series takes patch releases "
            f"only; the changelog fragments ask for a {bump} release",
            file=sys.stderr,
        )
        sys.exit(1)
    new = bump_version(current, bump)

    print(f"Version: {current} -> {new} ({bump})")

    update_file(pyproject, new)
    sync_bundle_versions(bundle_path, new)


if __name__ == "__main__":
    main()
