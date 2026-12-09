"""Generate pip extras from the canonical PolicyEngine bundle manifest."""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - for local Python 3.10 users.
    import tomli as tomllib  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
BUNDLE_MANIFEST = (
    REPO_ROOT / "src" / "policyengine" / "data" / "bundle" / "manifest.json"
)
# Other maintenance subcommands explicitly load runtime helpers after this
# module; retain their source-checkout and country-import behavior.
os.environ.setdefault("POLICYENGINE_SKIP_COUNTRY_IMPORTS", "1")
sys.path.insert(0, str(REPO_ROOT / "src"))

# These commands run before dependencies are installed in release/PR CI. Load
# the same stdlib-only validator used at runtime without importing policyengine.
_VALIDATION_SPEC = importlib.util.spec_from_file_location(
    "_policyengine_bundle_validation",
    REPO_ROOT / "src" / "policyengine" / "provenance" / "bundle_validation.py",
)
assert _VALIDATION_SPEC is not None and _VALIDATION_SPEC.loader is not None
_VALIDATION_MODULE = importlib.util.module_from_spec(_VALIDATION_SPEC)
_VALIDATION_SPEC.loader.exec_module(_VALIDATION_MODULE)
validate_bundle_measurements = _VALIDATION_MODULE.validate_bundle_measurements
validate_dataset_overlays = _VALIDATION_MODULE.validate_dataset_overlays

OPTIONAL_DEPENDENCIES_HEADER = "[project.optional-dependencies]"
NEXT_SECTION_PATTERN = re.compile(r"\n\[tool\.setuptools\]", re.MULTILINE)
RETIRED_BUNDLE_EXTRAS = {
    "data",
    "full",
    "uk-data",
    "uk-full",
    "us-data",
    "us-full",
}
# Every country extra also installs microcosm-geo, which resolves household
# geography for calculate_household. It is not a bundle package: the base
# install leaves it out so ``import policyengine`` works without it.
COUNTRY_EXTRA_REQUIREMENTS = ["microcosm-geo>=0.1.0"]


def load_bundle_manifest(path: Path = BUNDLE_MANIFEST) -> dict[str, Any]:
    bundle = json.loads(path.read_text())
    validate_bundle_measurements(bundle)
    return bundle


def write_bundle_manifest(
    bundle: Mapping[str, Any], path: Path = BUNDLE_MANIFEST
) -> None:
    path.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n")


def normalized_manifest(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical on-disk manifest with derived convenience fields.

    ``manifest.json`` is the single editable/runtime manifest. We still
    normalize redundant convenience fields such as package install requirements
    so release assets and runtime commands can consume one stable shape.
    """

    validate_bundle_measurements(bundle)
    packages = {
        key: {
            **value,
            "install_requirement": exact_requirement(value),
        }
        for key, value in bundle["packages"].items()
    }
    manifest = copy.deepcopy(dict(bundle))
    manifest["packages"] = packages
    manifest.pop("source", None)
    manifest["citation"] = {
        "title": f"PolicyEngine bundle {bundle['bundle_version']}",
        "version": bundle["bundle_version"],
        "type": "software-bundle",
        "publisher": "PolicyEngine",
    }
    return manifest


def manifest_text(bundle: Mapping[str, Any]) -> str:
    return json.dumps(normalized_manifest(bundle), indent=2, sort_keys=True) + "\n"


def update_pyproject_text(pyproject_text: str, bundle: Mapping[str, Any]) -> str:
    pyproject = tomllib.loads(pyproject_text)
    optional = pyproject["project"].get("optional-dependencies", {})
    bundle_extras = bundle["extras"]

    kept_extras: dict[str, list[str]] = {}
    for name, dependencies in optional.items():
        if name == "dev" or name in bundle_extras or name in RETIRED_BUNDLE_EXTRAS:
            continue
        kept_extras[name] = list(dependencies)

    generated_extras = {
        name: [
            exact_requirement(bundle["packages"][package_name])
            for package_name in package_names
        ]
        + COUNTRY_EXTRA_REQUIREMENTS
        for name, package_names in bundle_extras.items()
    }

    first_party_package_names = {
        normalized_requirement_name(component["name"])
        for component in bundle["packages"].values()
    }
    dev_dependencies = [
        dependency
        for dependency in optional.get("dev", [])
        if normalized_requirement_name(dependency) not in first_party_package_names
    ]
    for package_name in bundle_extras.get("models", []):
        dev_dependencies.append(exact_requirement(bundle["packages"][package_name]))

    replacement = format_optional_dependencies(
        {
            **kept_extras,
            **generated_extras,
            "dev": dev_dependencies,
        }
    )
    start = pyproject_text.index(OPTIONAL_DEPENDENCIES_HEADER)
    next_section = NEXT_SECTION_PATTERN.search(pyproject_text, start)
    if next_section is None:
        raise ValueError("Could not find section after project.optional-dependencies.")
    return (
        pyproject_text[:start]
        + replacement
        + pyproject_text[next_section.start() + 1 :]
    )


def exact_requirement(component: Mapping[str, Any]) -> str:
    requirement = f"{component['name']}=={component['version']}"
    markers = component.get("markers")
    if markers:
        requirement += f"; {markers}"
    return requirement


def normalized_requirement_name(dependency: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9_.-]+)", dependency)
    if match is None:
        return ""
    return match.group(1).replace("_", "-").lower()


def format_optional_dependencies(extras: Mapping[str, list[str]]) -> str:
    lines = [OPTIONAL_DEPENDENCIES_HEADER]
    for extra_name, dependencies in extras.items():
        lines.append(f"{extra_name} = [")
        for dependency in dependencies:
            lines.append(f'    "{dependency}",')
        lines.append("]")
    return "\n".join(lines) + "\n\n"


def write_or_check(path: Path, content: str, *, check: bool) -> bool:
    if path.exists() and path.read_text() == content:
        return False
    if check:
        print(f"{path.relative_to(REPO_ROOT)} is not up to date.", file=sys.stderr)
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    print(f"Updated {path.relative_to(REPO_ROOT)}")
    return True


def generate(*, check: bool = False) -> int:
    bundle = load_bundle_manifest(BUNDLE_MANIFEST)
    changed = False
    changed |= write_or_check(BUNDLE_MANIFEST, manifest_text(bundle), check=check)
    changed |= write_or_check(
        PYPROJECT,
        update_pyproject_text(PYPROJECT.read_text(), bundle),
        check=check,
    )
    return 1 if check and changed else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if generated files are not up to date.",
    )
    args = parser.parse_args()
    return generate(check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
