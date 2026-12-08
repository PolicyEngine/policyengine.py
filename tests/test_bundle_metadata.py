import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

from policyengine import bundle
from policyengine.cli import main as cli_main


def _load_export_script():
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    spec = importlib.util.spec_from_file_location(
        "export_bundle_release_assets",
        scripts_dir / "export_bundle_release_assets.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_bundle_manifest_exposes_model_and_country_extras():
    manifest = bundle.get_current_bundle()

    assert manifest["bundle_version"] == manifest["policyengine_version"]
    assert set(manifest["extras"]) == {"models", "uk", "us"}
    assert manifest["extras"]["models"] == [
        "policyengine-core",
        "policyengine-us",
        "policyengine-uk",
        "spm-calculator",
    ]
    assert manifest["extras"]["us"] == [
        "policyengine-core",
        "policyengine-us",
        "spm-calculator",
    ]
    assert manifest["extras"]["uk"] == [
        "policyengine-core",
        "policyengine-uk",
    ]
    assert "policyengine-uk-data" not in manifest["packages"]
    assert "policyengine-us-data" not in manifest["packages"]


def test_generated_us_extras_preserve_legacy_spm_compatibility(monkeypatch):
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts_dir))
    from generate_bundle_artifacts import update_pyproject_text

    pyproject_path = scripts_dir.parent / "pyproject.toml"
    original = pyproject_path.read_text()
    generated = update_pyproject_text(original, bundle.get_current_bundle())
    # Regeneration and a later release must retain the constraint in every US
    # installation surface, including dev; the UK-only extra does not need it.
    assert generated == original
    for extra in ("us", "models", "dev"):
        section = generated.split(f"\n{extra} = [\n", 1)[1].split("\n]", 1)[0]
        assert '"spm-calculator==1.1.0"' in section
    uk_section = generated.split("\nuk = [\n", 1)[1].split("\n]", 1)[0]
    assert "spm-calculator" not in uk_section


def test_bundle_manifest_carries_uk_data_release():
    release = bundle.get_current_bundle()["data_releases"]["uk"]

    assert release["data_producer"] == "populace"
    assert release["data_package"]["name"] == "microcosm-data"
    assert release["data_package"]["repo_type"] == "dataset"
    assert release["default_dataset"] == "microcosm_uk_2024_25"
    # A build-folder certificate names the build: its manifest sits in the
    # build's own folder of the national release.
    assert release["version"] == release["certification"]["data_build_id"]
    assert release["data_package"]["release_manifest_path"] == (
        f"releases/microcosm-uk-2024-25-national/{release['version']}/release_manifest.json"
    )
    assert release["default_dataset_uri"].startswith(
        "hf://policyengine/populace-uk-private/"
    )


def test_bundle_manifest_cli_outputs_json(capsys):
    exit_code = cli_main(["bundle", "manifest"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["bundle_version"] == payload["policyengine_version"]
    assert set(payload["packages"]) >= {
        "policyengine",
        "policyengine-core",
        "policyengine-us",
        "policyengine-uk",
    }


def test_bundle_verify_packages_only_cli_outputs_json(monkeypatch, capsys):
    manifest = bundle.get_current_bundle()
    versions = {
        component["name"]: component["version"]
        for component in manifest["packages"].values()
    }
    monkeypatch.setattr(bundle.metadata, "version", lambda name: versions[name])

    exit_code = cli_main(
        [
            "bundle",
            "verify",
            "--country",
            "us",
            "--country",
            "uk",
            "--packages-only",
            "--json",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["matched"] is True
    assert payload["datasets"] == []


def test_export_release_assets_writes_bundle_assets(monkeypatch, tmp_path):
    other_helper = ModuleType("generate_bundle_artifacts")
    other_helper.REPO_ROOT = tmp_path / "foreign"
    other_helper.BUNDLE_MANIFEST = other_helper.REPO_ROOT / "manifest.json"
    monkeypatch.setitem(sys.modules, other_helper.__name__, other_helper)
    export_script = _load_export_script()
    manifest = bundle.get_current_bundle()
    version = manifest["bundle_version"]
    monkeypatch.setattr(
        sys,
        "argv",
        ["export_bundle_release_assets", "--dist-dir", str(tmp_path)],
    )

    assert export_script.main() == 0

    bundle_manifest = tmp_path / f"policyengine-bundle-{version}.json"
    assert bundle_manifest.exists()
    assert json.loads(bundle_manifest.read_text()) == manifest
    assert (
        f"policyengine=={manifest['policyengine_version']}"
        in (tmp_path / f"policyengine-bundle-{version}.constraints.txt").read_text()
    )
    assert (
        "spm-calculator==1.1.0"
        in (tmp_path / f"policyengine-bundle-{version}.constraints.txt").read_text()
    )
    assert (
        "PolicyEngine bundle"
        in (tmp_path / f"policyengine-bundle-{version}.citation.txt").read_text()
    )


def test_dataset_overlays_may_not_shadow_certified_names():
    import copy

    import pytest

    from policyengine.provenance.bundle_validation import validate_dataset_overlays

    current = bundle.get_current_bundle()
    validate_dataset_overlays(current)

    release = current["data_releases"]["uk"]
    for name in (release["default_dataset"], next(iter(release["datasets"]))):
        shadowing = copy.deepcopy(current)
        shadowing["dataset_overlays"]["uk"][name] = {"path": f"{name}.h5"}
        with pytest.raises(ValueError) as error:
            validate_dataset_overlays(shadowing)
        assert str(error.value) == (
            f"dataset_overlays.uk shadows certified datasets: {name}. "
            "Overlays must preserve the certified default and every exact certified "
            "dataset key. Remove those overlays."
        )
