"""Prepare a PR that only updates package pins in the PolicyEngine bundle."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Mapping

import generate_bundle_artifacts

BUNDLE_MANIFEST = generate_bundle_artifacts.BUNDLE_MANIFEST
REPO_ROOT = generate_bundle_artifacts.REPO_ROOT
generate = generate_bundle_artifacts.generate
load_bundle_manifest = generate_bundle_artifacts.load_bundle_manifest
write_bundle_manifest = generate_bundle_artifacts.write_bundle_manifest

PACKAGE_ARGS = {
    "core": "policyengine-core",
    "us": "policyengine-us",
    "uk": "policyengine-uk",
}


def write_changelog(message: str, fragment_name: str) -> None:
    changelog_dir = REPO_ROOT / "changelog.d"
    changelog_dir.mkdir(exist_ok=True)
    path = changelog_dir / fragment_name
    path.write_text(message.strip() + "\n")
    print(f"Updated {path.relative_to(REPO_ROOT)}")


def update_package_pins(bundle: Mapping[str, Any], args: argparse.Namespace) -> dict:
    updated = dict(bundle)
    packages = {key: dict(value) for key, value in bundle["packages"].items()}
    updated["packages"] = packages
    for arg_name, package_key in PACKAGE_ARGS.items():
        version = getattr(args, arg_name)
        if version:
            packages[package_key]["version"] = version
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare a package-pin-only PolicyEngine bundle PR."
    )
    for arg_name, package_key in PACKAGE_ARGS.items():
        parser.add_argument(
            f"--{arg_name.replace('_', '-')}",
            dest=arg_name,
            help=f"Exact version for {package_key}.",
        )
    parser.add_argument(
        "--changelog",
        default="Update the certified PolicyEngine bundle pins.",
        help="Patch changelog text to include with the bundle update.",
    )
    parser.add_argument(
        "--fragment-name",
        default="bundle-update.fixed.md",
        help="Changelog fragment filename under changelog.d/.",
    )
    args = parser.parse_args(argv)

    source = getattr(generate_bundle_artifacts, "__file__", None)
    local_helper = Path(__file__).resolve().with_name("generate_bundle_artifacts.py")
    if source and Path(source).resolve() != local_helper:
        parser.error("generate_bundle_artifacts must come from this checkout.")

    bundle = update_package_pins(load_bundle_manifest(), args)
    write_bundle_manifest(bundle)
    print(f"Updated {BUNDLE_MANIFEST.relative_to(REPO_ROOT)}")
    generate(check=False)
    write_changelog(args.changelog, args.fragment_name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
