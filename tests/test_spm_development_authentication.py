"""Candidate metadata must authenticate the code Python actually resolves."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("skip_setting", [None, "0"], ids=["absent", "preset"])
def test_imported_native_spm_check_restores_state_on_import_error(
    tmp_path, monkeypatch, skip_setting
):
    from scripts import check_native_spm_loading as script
    from tests.fixtures import spm_development

    # Use the real bootstrap without requiring candidate wheels or microdata.
    helper = tmp_path / "tests" / "fixtures" / "spm_development.py"
    helper.parent.mkdir(parents=True)
    helper.write_text(
        "from tests.fixtures.spm_development import activate_spm_development_manifest\n"
    )
    script_path = tmp_path / "scripts" / "check_native_spm_loading.py"
    monkeypatch.setattr(script, "__file__", str(script_path))
    manifest = tmp_path / "development.json"
    candidate_packages = ("policyengine-us", "policyengine-core", "spm-calculator")
    manifest.write_text(
        json.dumps(
            {
                "development": {"data_certification": "not_certified"},
                "packages": {name: {"version": "1"} for name in candidate_packages},
            }
        )
    )
    monkeypatch.setattr(
        spm_development, "metadata", SimpleNamespace(version=lambda _: "1")
    )
    monkeypatch.setattr(
        spm_development, "_verify_local_wheel_installations", lambda _: {}
    )
    monkeypatch.delitem(
        sys.modules, "policyengine.tax_benefit_models.us.model", raising=False
    )
    monkeypatch.setitem(sys.modules, "policyengine", None)
    skip_flag = "POLICYENGINE_SKIP_COUNTRY_IMPORTS"
    monkeypatch.setenv(skip_flag, "0")
    if skip_setting is None:
        monkeypatch.delenv(skip_flag)
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(script_path),
            "--candidate-h5",
            str(tmp_path / "candidate.h5"),
            "--producer-src",
            str(tmp_path),
            "--development-manifest",
            str(manifest),
            "--wheel",
            str(tmp_path / "candidate.whl"),
        ],
    )
    path, entries = sys.path, sys.path[:]

    with pytest.raises(ModuleNotFoundError, match="policyengine"):
        script.main()

    assert os.environ.get(skip_flag) == skip_setting
    assert sys.path is path and sys.path == entries
    assert not sys.dont_write_bytecode


def _probe(tmp_path, payload, setup):
    manifest = tmp_path / "development.json"
    manifest.write_text(json.dumps(payload))
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    script = "\n".join(
        [
            "import importlib.util, json, sys, types",
            "from pathlib import Path",
            "from tests.fixtures.spm_development import _verify_local_wheel_installations",
            f"payload = json.loads(Path({str(manifest)!r}).read_text())",
            setup,
            "_verify_local_wheel_installations(payload)",
            "assert 'policyengine_us' not in sys.modules",
            "assert 'spm_calculator' not in sys.modules",
            "print('Candidate import sources authenticated before country imports')",
        ]
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.fixture
def candidate_manifest():
    from tests.fixtures.spm_development import _DEVELOPMENT_MANIFEST

    if _DEVELOPMENT_MANIFEST is None:
        pytest.skip("Requires the explicit local-wheel development manifest")
    return _DEVELOPMENT_MANIFEST


def test_authenticates_real_candidate_before_import(tmp_path, candidate_manifest):
    result = _probe(tmp_path, candidate_manifest, "")
    assert result.returncode == 0, result.stderr
    assert "authenticated before country imports" in result.stdout


@pytest.mark.parametrize(
    "import_name", ["policyengine_us", "spm_calculator", "policyengine_core"]
)
def test_rejects_pythonpath_shadow_before_executing_it(
    tmp_path, candidate_manifest, import_name
):
    shadow = tmp_path / "shadow"
    package = shadow / import_name
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "raise AssertionError('Shadow package was executed')\n"
    )
    result = _probe(
        tmp_path, candidate_manifest, f"sys.path.insert(0, {str(shadow)!r})"
    )
    assert result.returncode != 0
    assert f"Unexpected import source for {import_name}" in result.stderr
    assert "Shadow package was executed" not in result.stderr


def test_rejects_preloaded_submodule_outside_authenticated_wheel(
    tmp_path, candidate_manifest
):
    source = tmp_path / "foreign_spm.py"
    source.write_text("# Foreign module, never executed\n")
    result = _probe(
        tmp_path,
        candidate_manifest,
        "\n".join(
            [
                "module = types.ModuleType('policyengine_us.spm')",
                f"module.__file__ = {str(source)!r}",
                "module.__spec__ = importlib.util.spec_from_file_location("
                "module.__name__, module.__file__)",
                "sys.modules[module.__name__] = module",
            ]
        ),
    )
    assert result.returncode != 0
    assert "Unexpected loaded import source for policyengine_us.spm" in result.stderr
