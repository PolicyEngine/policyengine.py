"""Importing a maintenance script leaves the interpreter as it was.

Tests import the scripts under ``scripts/`` as modules. A script that put the
checkout's ``src`` first on ``sys.path`` when imported made every later test in
the session read ``src/policyengine.egg-info``, which editable setuptools
installs leave behind, as the installed distribution's metadata (#623).
Scripts can configure the interpreter when run directly. Calling an imported
script's entry point must restore any temporary changes to the import path.
"""

import json
import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.fixtures.import_path import (
    CHECKOUT,
    COLLECTION_IMPORT_PATH_CHANGES,
    SCRIPTS_DIR,
    SKIP_COUNTRY_IMPORTS,
    import_path_changes,
)

SCRIPT_NAMES = sorted(path.stem for path in SCRIPTS_DIR.glob("*.py"))

# Runs outside pytest, with sibling scripts removed from the module cache
# before each import. The installed policyengine package is shared.
PROBE = """
import importlib, json, os, sys

scripts_dir, names = sys.argv[1], sys.argv[2:]
# Import policyengine once without the country models: the scripts' imports of
# it are then cheap, and an environment default a script sets stays visible.
os.environ["POLICYENGINE_SKIP_COUNTRY_IMPORTS"] = "1"
import policyengine
del os.environ["POLICYENGINE_SKIP_COUNTRY_IMPORTS"]
sys.path.insert(0, scripts_dir)
results = {}
for name in names:
    for script in names:
        sys.modules.pop(script, None)
    path, environment = list(sys.path), dict(os.environ)
    try:
        importlib.import_module(name)
    except BaseException as error:
        results[name] = {"error": f"{type(error).__name__}: {error}"}
    else:
        results[name] = {
            "path_before": path,
            "path_after": list(sys.path),
            "environment_changes": {
                key: [environment.get(key), os.environ.get(key)]
                for key in sorted(set(environment) | set(os.environ))
                if environment.get(key) != os.environ.get(key)
            },
        }
    sys.path[:] = path
    os.environ.clear()
    os.environ.update(environment)
print(json.dumps(results))
"""


@pytest.fixture(scope="module")
def script_imports(tmp_path_factory):
    environment = {
        key: value for key, value in os.environ.items() if key != SKIP_COUNTRY_IMPORTS
    }
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(SCRIPTS_DIR), *SCRIPT_NAMES],
        cwd=tmp_path_factory.mktemp("script-imports"),
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def test_the_probe_covers_the_release_scripts():
    assert {"bundle", "certify_data_release", "generate_bundle_artifacts"} <= set(
        SCRIPT_NAMES
    )


@pytest.mark.parametrize("name", SCRIPT_NAMES)
def test_importing_a_script_leaves_sys_path_alone(script_imports, name):
    outcome = script_imports[name]
    assert "error" not in outcome, outcome.get("error")
    before, after = outcome["path_before"], outcome["path_after"]
    assert after == before, f"importing scripts/{name}.py changed sys.path"


@pytest.mark.parametrize("name", SCRIPT_NAMES)
def test_importing_a_script_leaves_the_environment_alone(script_imports, name):
    outcome = script_imports[name]
    assert "error" not in outcome, outcome.get("error")
    assert outcome["environment_changes"] == {}


def test_collecting_tests_leaves_sys_path_alone(pytestconfig):
    assert pytestconfig.stash[COLLECTION_IMPORT_PATH_CHANGES] == []


def test_policyengine_metadata_is_read_as_in_a_fresh_interpreter():
    """Nothing in the session changes which policyengine metadata is read.

    A fresh interpreter in the same environment is the baseline, so a setup
    that reads ``src``'s egg-info from the start (``PYTHONPATH=src``) passes.
    """

    fresh = subprocess.run(
        [
            sys.executable,
            "-c",
            "from importlib import metadata; "
            "print(metadata.distribution('policyengine').locate_file(''))",
        ],
        cwd=CHECKOUT,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    here = metadata.distribution("policyengine").locate_file("")
    assert Path(here).resolve() == Path(fresh.stdout.strip()).resolve()


SRC = str(CHECKOUT / "src")
CHECKOUT_ENTRIES = [SRC, str(SCRIPTS_DIR), str(CHECKOUT)]
OUTSIDE_ENTRIES = ["/opt/python/lib", "/opt/python/site-packages", "/opt/vendor"]
paths = st.lists(st.sampled_from(CHECKOUT_ENTRIES + OUTSIDE_ENTRIES), max_size=8)


def test_a_second_src_ahead_of_site_packages_is_a_change():
    # An editable install's .pth lists src after site-packages, so prepending
    # the same string adds no new entry but changes which metadata is read.
    before = ["/opt/python/lib", "/opt/python/site-packages", SRC]
    assert import_path_changes(before, [SRC, *before]) == [f"added another {SRC!r}"]


@given(paths)
def test_an_unchanged_path_has_no_changes(path):
    assert import_path_changes(path, list(path)) == []


@given(paths, st.data())
def test_adding_a_checkout_entry_anywhere_is_a_change(path, data):
    index = data.draw(st.integers(0, len(path)))
    entry = data.draw(st.sampled_from(CHECKOUT_ENTRIES))
    assert import_path_changes(path, [*path[:index], entry, *path[index:]])


@given(paths, st.data())
def test_adding_a_new_entry_outside_the_checkout_is_not_a_change(path, data):
    index = data.draw(st.integers(0, len(path)))
    after = [*path[:index], "/opt/new", *path[index:]]
    assert import_path_changes(path, after) == []


@given(paths.filter(bool), st.data())
def test_removing_an_entry_is_a_change(path, data):
    index = data.draw(st.integers(0, len(path) - 1))
    assert import_path_changes(path, [*path[:index], *path[index + 1 :]])


@given(paths, st.data())
def test_reordering_entries_is_a_change_exactly_when_the_order_differs(path, data):
    after = data.draw(st.permutations(path))
    assert bool(import_path_changes(path, after)) == (list(after) != path)


def test_bundle_can_run_when_imported_from_the_checkout():
    code = """
import os
import sys

path, environment = list(sys.path), dict(os.environ)
from scripts import bundle, certify_data_release
assert callable(certify_data_release.main)
assert bundle.main(["check"]) == 0
assert sys.path == path
assert dict(os.environ) == environment
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=CHECKOUT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ("-S", "scripts/bundle.py", "check"),
        ("scripts/certify_data_release.py", "--help"),
        ("scripts/generate_receipt_schemas.py", "--check"),
    ],
)
def test_entry_points_set_up_their_own_imports(arguments):
    environment = {
        key: value for key, value in os.environ.items() if key != SKIP_COUNTRY_IMPORTS
    }
    result = subprocess.run(
        [sys.executable, *arguments],
        cwd=CHECKOUT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
