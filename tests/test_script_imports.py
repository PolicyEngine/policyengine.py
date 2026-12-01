"""Importing a maintenance script leaves the interpreter as it was.

Tests import the scripts under ``scripts/`` as modules. A script that put the
checkout's ``src`` first on ``sys.path`` when imported made every later test in
the session read ``src/policyengine.egg-info``, which editable setuptools
installs leave behind, as the installed distribution's metadata (#623).
Scripts can configure the interpreter when run directly. Calling an imported
script's entry point must restore any temporary changes to the import path.

For successful imports, the probe reports only the names of environment
variables that changed. Import failures report the exception type and message.
Subprocess failures report captured output.
"""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from importlib import metadata
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Event
from types import ModuleType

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

# Run outside pytest. The warm probe shares an already imported policyengine
# package. A cold probe imports one script in a fresh interpreter.
PROBE = """
import importlib, json, os, sys

scripts_dir, mode, *names = sys.argv[1:]
if mode == "warm":
    # Keep the batch fast and let the snapshots see any skip flag a script sets.
    os.environ["POLICYENGINE_SKIP_COUNTRY_IMPORTS"] = "1"
    import policyengine
    del os.environ["POLICYENGINE_SKIP_COUNTRY_IMPORTS"]
else:
    assert len(names) == 1
    assert "policyengine" not in sys.modules
    assert "POLICYENGINE_SKIP_COUNTRY_IMPORTS" not in os.environ
sys.path.insert(0, scripts_dir)
results = {}
for name in names:
    for script in names:
        sys.modules.pop(script, None)
    path, environment = list(sys.path), dict(os.environ)
    try:
        importlib.import_module(name)
    except BaseException as error:
        results[name] = {"error": f"{type(error).__name__}: {error!s}"}
    else:
        results[name] = {
            "path_before": path,
            "path_after": list(sys.path),
            "environment_changes": [
                key
                for key in sorted(set(environment) | set(os.environ))
                if environment.get(key) != os.environ.get(key)
            ],
            "policyengine_imported": "policyengine" in sys.modules,
        }
    sys.path[:] = path
    os.environ.clear()
    os.environ.update(environment)
print(json.dumps(results))
"""


def _run_import_probe(cwd, scripts_dir, names, *, warm=False):
    environment = dict(os.environ)
    environment.pop(SKIP_COUNTRY_IMPORTS, None)
    # Resolve entries before moving the subprocess outside the checkout.
    if pythonpath := environment.get("PYTHONPATH"):
        environment["PYTHONPATH"] = os.pathsep.join(
            os.path.abspath(entry) for entry in pythonpath.split(os.pathsep)
        )
    mode = "warm" if warm else "cold"
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(scripts_dir), mode, *names],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def script_imports(tmp_path_factory):
    return _run_import_probe(
        tmp_path_factory.mktemp("script-imports"), SCRIPTS_DIR, SCRIPT_NAMES, warm=True
    )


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
    assert outcome["environment_changes"] == []


def test_import_probe_resolves_relative_pythonpath(tmp_path, monkeypatch):
    source = tmp_path / "src"
    source.mkdir()
    (source / "probe_dependency.py").touch()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "probe_script.py").write_text("import probe_dependency\n")
    child = tmp_path / "child"
    child.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", "src")

    outcome = _run_import_probe(child, scripts, ["probe_script"], warm=True)[
        "probe_script"
    ]
    assert "error" not in outcome, outcome.get("error")


def test_import_probe_reports_only_changed_environment_names(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_REMOVED", "fixture-old")
    monkeypatch.setenv("PROBE_UPDATED", "fixture-before")
    monkeypatch.delenv("PROBE_ADDED", raising=False)
    (tmp_path / "probe_script.py").write_text(
        "import os\n"
        "del os.environ['PROBE_REMOVED']\n"
        "os.environ['PROBE_UPDATED'] = 'fixture-after'\n"
        "os.environ['PROBE_ADDED'] = ''\n"
    )

    outcome = _run_import_probe(tmp_path, tmp_path, ["probe_script"], warm=True)[
        "probe_script"
    ]
    assert "error" not in outcome, outcome.get("error")
    assert outcome["environment_changes"] == [
        "PROBE_ADDED",
        "PROBE_REMOVED",
        "PROBE_UPDATED",
    ]


def test_import_probe_reports_exception_type_and_message(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_DUMMY_TOKEN", "fixture-value")
    (tmp_path / "probe_script.py").write_text(
        "import os\n"
        "class ProbeError(RuntimeError):\n"
        "    def __format__(self, spec):\n"
        "        return 'extra diagnostic'\n"
        "raise ProbeError(os.environ.pop('PROBE_DUMMY_TOKEN'))\n"
    )

    outcome = _run_import_probe(tmp_path, tmp_path, ["probe_script"])["probe_script"]
    assert outcome == {"error": "ProbeError: fixture-value"}


def test_cold_import_probe_detects_policyengine_side_effects(tmp_path, monkeypatch):
    (tmp_path / "policyengine.py").write_text(
        "import os\n"
        "if 'POLICYENGINE_SKIP_COUNTRY_IMPORTS' not in os.environ:\n"
        "    os.environ['PROBE_COLD_IMPORT'] = 'fixture-value'\n"
    )
    (tmp_path / "probe_script.py").write_text("import policyengine\n")
    monkeypatch.delenv("PROBE_COLD_IMPORT", raising=False)
    monkeypatch.setenv(SKIP_COUNTRY_IMPORTS, "1")

    outcome = _run_import_probe(tmp_path, tmp_path, ["probe_script"])["probe_script"]
    assert "error" not in outcome, outcome.get("error")
    assert "PROBE_COLD_IMPORT" in outcome["environment_changes"]


def test_cold_import_of_certify_data_release_leaves_the_interpreter_alone(tmp_path):
    name = "certify_data_release"
    outcome = _run_import_probe(tmp_path, SCRIPTS_DIR, [name])[name]
    assert "error" not in outcome, outcome.get("error")
    assert outcome["policyengine_imported"]
    assert outcome["path_after"] == outcome["path_before"]
    assert outcome["environment_changes"] == []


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


def test_bundle_main_prefers_this_checkout_scripts(tmp_path):
    other_scripts = tmp_path / "scripts"
    other_scripts.mkdir()
    (other_scripts / "generate_trace_tros.py").touch()
    code = """
import sys
from importlib.util import find_spec
from pathlib import Path

from scripts import bundle

other_scripts, scripts_dir = sys.argv[1:]
sys.path[:0] = [other_scripts, scripts_dir]
path = list(sys.path)

def check_tros(*, strict):
    helper = find_spec("generate_trace_tros")
    assert helper.origin == str(Path(scripts_dir, "generate_trace_tros.py")), helper.origin
    return 0

bundle._check_tros = check_tros
assert bundle.main(["check", "--include-tros"]) == 0
assert sys.path == path
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(other_scripts), str(SCRIPTS_DIR)],
        cwd=CHECKOUT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_bundle_main_replaces_a_cached_foreign_tro_helper(tmp_path, monkeypatch):
    from policyengine.provenance import manifest
    from scripts import bundle

    def fetch_data_manifest(country):
        helper = sys._getframe(1).f_globals
        invoked.append(Path(helper["__file__"]).resolve())
        invoked.append(
            Path(helper["validate_registry_artifacts"].__code__.co_filename).resolve()
        )
        raise stopped

    invoked = []
    stopped = RuntimeError("Reached the local data-fetch stub")
    monkeypatch.setattr(manifest, "get_data_release_manifest", fetch_data_manifest)

    other = tmp_path / "other"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(other), "HEAD"],
        cwd=CHECKOUT,
        check=True,
        timeout=60,
    )
    try:
        monkeypatch.syspath_prepend(str(other / "scripts"))
        foreign = {}
        for name in ("release_lock", "generate_trace_tros"):
            spec = spec_from_file_location(name, other / "scripts" / f"{name}.py")
            module = module_from_spec(spec)
            monkeypatch.setitem(sys.modules, name, module)
            spec.loader.exec_module(module)
            foreign[name] = module
        path = sys.path[:]

        with pytest.raises(RuntimeError) as error:
            bundle.main(["check", "--include-tros"])

        assert error.value is stopped
        assert sys.path == path
        assert all(sys.modules[name] is module for name, module in foreign.items())
        assert invoked == [
            SCRIPTS_DIR / "generate_trace_tros.py",
            SCRIPTS_DIR / "release_lock.py",
        ]
    finally:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(other)],
            cwd=CHECKOUT,
            check=True,
            timeout=60,
        )


@pytest.fixture
def overlapping_calls():
    entered = [Event(), Event()]
    release = [Event(), Event()]
    next_call = iter(range(2))

    def pause():
        index = next(next_call)
        entered[index].set()
        assert release[index].wait(30)

    def run(call):
        second_started = Event()

        def second():
            second_started.set()
            return call()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_call = pool.submit(call)
            try:
                assert entered[0].wait(30)
                second_call = pool.submit(second)
                assert second_started.wait(30)
                # Give an unguarded B time to reach its body before A exits.
                entered[1].wait(2)
                release[0].set()
                assert wait([first_call], timeout=30).done
            finally:
                for event in release:
                    event.set()
        return first_call, second_call

    return pause, run


def test_overlapping_bundle_calls_restore_the_import_state(
    monkeypatch, overlapping_calls
):
    from scripts import bundle

    pause, run = overlapping_calls

    def check(args):
        pause()
        return 0

    monkeypatch.setattr(bundle, "_check", check)
    monkeypatch.setattr(sys, "path", [*sys.path, str(SCRIPTS_DIR)])
    name = "generate_trace_tros"
    sentinel = ModuleType(name)
    monkeypatch.setitem(sys.modules, name, sentinel)
    path, entries = sys.path, sys.path[:]

    calls = run(lambda: bundle.main(["check"]))

    assert [call.result() for call in calls] == [0, 0]
    assert sys.modules[name] is sentinel
    assert sys.path is path and sys.path == entries


def test_overlapping_vector_builds_restore_the_import_state(
    monkeypatch, overlapping_calls
):
    from scripts import generate_ordered_scenario_vectors as generator

    pause, run = overlapping_calls
    build = generator._build_vectors

    def build_after_pause(modifiers):
        pause()
        return build(modifiers)

    monkeypatch.setattr(generator, "_build_vectors", build_after_pause)
    name = "tests.ordered_receipt_modifiers"
    sentinel = ModuleType(name)
    monkeypatch.setitem(sys.modules, name, sentinel)
    path, entries = sys.path, sys.path[:]
    expected = json.loads(generator.PATH.read_bytes())

    calls = run(generator.build_vectors)

    assert sys.path is path and sys.path == entries
    assert ([call.exception() for call in calls], sys.modules.get(name)) == (
        [None, None],
        sentinel,
    )
    assert all(call.result() == expected for call in calls)


@pytest.mark.parametrize("seeded", [True, False], ids=["cached", "absent"])
def test_vector_build_restores_the_modifier_module_after_an_error(monkeypatch, seeded):
    from scripts import generate_ordered_scenario_vectors as generator

    name = "tests.ordered_receipt_modifiers"
    sentinel = ModuleType(name)
    if seeded:
        monkeypatch.setitem(sys.modules, name, sentinel)
    else:
        monkeypatch.delitem(sys.modules, name, raising=False)
    failure = RuntimeError("Build failed")

    def fail(modifiers):
        assert sys.modules[name] is modifiers
        raise failure

    monkeypatch.setattr(generator, "_build_vectors", fail)
    with pytest.raises(RuntimeError) as error:
        generator.build_vectors()

    assert error.value is failure
    if seeded:
        assert sys.modules[name] is sentinel
    else:
        assert name not in sys.modules


def test_ordered_scenario_vectors_build_outside_the_checkout(tmp_path):
    code = """
import json
import sys

import generate_ordered_scenario_vectors as generator

path = list(sys.path)
assert str(generator.ROOT) not in path
vectors = generator.build_vectors()
assert sys.path == path
content = json.dumps(vectors, indent=2, sort_keys=True) + "\\n"
assert content.encode() == generator.PATH.read_bytes()
assert {
    leaf["module"]
    for case in vectors["valid"]
    for phase in ("before", "after")
    for leaf in case["plan"][phase]["modifier_leaves"]
} == {"tests.ordered_receipt_modifiers"}
"""
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((str(SCRIPTS_DIR), str(CHECKOUT / "src"))),
        "POLICYENGINE_SKIP_COUNTRY_IMPORTS": "1",
    }
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=environment,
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
