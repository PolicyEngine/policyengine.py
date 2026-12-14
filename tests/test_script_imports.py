"""Importing a maintenance script leaves the interpreter as it was.

Tests import the scripts under ``scripts/`` as modules. A script that put the
checkout's ``src`` first on ``sys.path`` when imported made every later test in
the session read ``src/policyengine.egg-info``, which editable setuptools
installs leave behind, as the installed distribution's metadata (#623).
Scripts can configure the interpreter when run directly. Calling an imported
script's entry point must restore any temporary changes to the import path.

The probe reports a path-change flag and the names of environment variables
that changed. Import failures also report the exception type. A nonzero
subprocess exit reports the exit status.
"""

import json
import os
import shutil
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
    COLLECTION_IMPORT_STATE_CHANGES,
    SCRIPTS_DIR,
    SKIP_COUNTRY_IMPORTS,
    import_path_changes,
    scripts_importable,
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
    original_path = sys.path
    path, environment = list(original_path), dict(os.environ)
    outcome = {}
    try:
        importlib.import_module(name)
    except BaseException as error:
        outcome["error"] = type(error).__name__
    outcome["path_changed"] = sys.path is not original_path or sys.path != path
    outcome["environment_changes"] = [
        key
        for key in sorted(set(environment) | set(os.environ))
        if environment.get(key) != os.environ.get(key)
    ]
    outcome["policyengine_imported"] = "policyengine" in sys.modules
    results[name] = outcome
    original_path[:] = path
    sys.path = original_path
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
    try:
        result = subprocess.run(
            [sys.executable, "-c", PROBE, str(scripts_dir), mode, *names],
            cwd=cwd,
            env=environment,
            capture_output=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise pytest.fail.Exception(
            "Import probe timed out after 300 seconds", pytrace=False
        ) from None
    if result.returncode:
        pytest.fail(
            f"Import probe exited with status {result.returncode}", pytrace=False
        )
    try:
        return json.loads(result.stdout.splitlines()[-1])
    except (IndexError, UnicodeDecodeError, json.JSONDecodeError):
        raise pytest.fail.Exception(
            "Import probe returned invalid JSON", pytrace=False
        ) from None


@pytest.fixture(scope="module")
def script_imports(tmp_path_factory):
    return _run_import_probe(
        tmp_path_factory.mktemp("script-imports"), SCRIPTS_DIR, SCRIPT_NAMES, warm=True
    )


def test_the_probe_covers_the_release_scripts():
    assert {
        "bundle",
        "certify_build",
        "certify_data_release",
        "compatibility_workflow",
        "generate_bundle_artifacts",
    } <= set(SCRIPT_NAMES)


@pytest.mark.parametrize("name", SCRIPT_NAMES)
def test_importing_a_script_leaves_sys_path_alone(script_imports, name):
    outcome = script_imports[name]
    assert "error" not in outcome, outcome
    assert not outcome["path_changed"], f"importing scripts/{name}.py changed sys.path"


@pytest.mark.parametrize("name", SCRIPT_NAMES)
def test_importing_a_script_leaves_the_environment_alone(script_imports, name):
    outcome = script_imports[name]
    assert "error" not in outcome, outcome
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
    assert "error" not in outcome, outcome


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
    assert "error" not in outcome, outcome
    assert outcome["environment_changes"] == [
        "PROBE_ADDED",
        "PROBE_REMOVED",
        "PROBE_UPDATED",
    ]


def test_import_probe_reports_only_safe_import_failure_details(tmp_path, monkeypatch):
    value = "fixture-value"
    monkeypatch.setenv("PROBE_DUMMY_TOKEN", value)
    (tmp_path / "probe_script.py").write_text(
        "import os, sys\n"
        "class ProbeError(RuntimeError):\n"
        "    def __format__(self, spec):\n"
        "        return 'extra diagnostic'\n"
        "value = os.environ.pop('PROBE_DUMMY_TOKEN')\n"
        "sys.path.append(value)\n"
        "raise ProbeError(value)\n"
    )

    outcome = _run_import_probe(tmp_path, tmp_path, ["probe_script"])["probe_script"]
    assert value not in json.dumps(outcome)
    assert outcome == {
        "error": "ProbeError",
        "path_changed": True,
        "environment_changes": ["PROBE_DUMMY_TOKEN"],
        "policyengine_imported": False,
    }


def test_import_probe_reports_only_subprocess_exit_status(tmp_path, monkeypatch):
    value = "fixture-value"
    monkeypatch.setenv("PROBE_DUMMY_TOKEN", value)
    (tmp_path / "probe_script.py").write_text(
        "import os, sys\n"
        "value = os.environ['PROBE_DUMMY_TOKEN']\n"
        "print(value, flush=True)\n"
        "print(value, file=sys.stderr, flush=True)\n"
        "os._exit(17)\n"
    )

    with pytest.raises(pytest.fail.Exception) as failure:
        _run_import_probe(tmp_path, tmp_path, ["probe_script"])
    assert value not in str(failure.value)
    assert str(failure.value) == "Import probe exited with status 17"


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
    assert "error" not in outcome, outcome
    assert "PROBE_COLD_IMPORT" in outcome["environment_changes"]


def test_cold_import_of_certify_data_release_leaves_the_interpreter_alone(tmp_path):
    name = "certify_data_release"
    outcome = _run_import_probe(tmp_path, SCRIPTS_DIR, [name])[name]
    assert "error" not in outcome, outcome
    assert outcome["policyengine_imported"]
    assert not outcome["path_changed"]
    assert outcome["environment_changes"] == []


def test_collecting_tests_leaves_import_state_alone(pytestconfig):
    assert pytestconfig.stash[COLLECTION_IMPORT_STATE_CHANGES] == []


def test_import_state_guard_covers_collection_and_module_fixtures(tmp_path):
    test_module = tmp_path / "test_import_state.py"
    test_module.write_text(
        """
import os

import pytest

from tests.fixtures.import_path import (
    COLLECTION_IMPORT_STATE_CHANGES,
    SKIP_COUNTRY_IMPORTS,
)

os.environ[SKIP_COUNTRY_IMPORTS] = "during collection"


def test_collection(pytestconfig):
    expected = f"changed {SKIP_COUNTRY_IMPORTS} from '1' to 'during collection'"
    assert expected in pytestconfig.stash[COLLECTION_IMPORT_STATE_CHANGES]


@pytest.fixture(scope="module")
def leaky_setup():
    os.environ[SKIP_COUNTRY_IMPORTS] = "during module setup"


@pytest.fixture(scope="module")
def leaky_teardown():
    yield
    os.environ[SKIP_COUNTRY_IMPORTS] = "during module teardown"


def test_setup(leaky_setup):
    pass


def test_teardown(leaky_teardown):
    pass
"""
    )
    config = tmp_path / "pytest.ini"
    config.write_text("[pytest]\n")
    pythonpath = [str(CHECKOUT)]
    if inherited_pythonpath := os.environ.get("PYTHONPATH"):
        pythonpath.append(inherited_pythonpath)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(config),
            "-p",
            "tests.fixtures.import_path",
            "-q",
            str(test_module),
        ],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(pythonpath),
            "PYTEST_ADDOPTS": "",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTEST_PLUGINS": "",
            SKIP_COUNTRY_IMPORTS: "1",
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "3 passed" in result.stdout and "2 errors" in result.stdout, output
    transition = f"changed {SKIP_COUNTRY_IMPORTS} from"
    assert f"{transition} 'during collection' to 'during module setup'" in output
    assert f"{transition} 'during module setup' to 'during module teardown'" in output


def test_scripts_importable_restores_the_original_list_after_rebinding(monkeypatch):
    path = list(sys.path)
    monkeypatch.setattr(sys, "path", path)
    saved = list(path)

    with scripts_importable():
        assert path == [str(SCRIPTS_DIR), *saved]
        sys.path = []

    assert sys.path is path
    assert path == saved


def test_policyengine_metadata_is_read_as_in_a_fresh_interpreter():
    """Nothing in the session changes which policyengine metadata is read.

    The fresh interpreter inherits the working directory and environment so
    relative ``PYTHONPATH`` entries resolve the same way as they did for pytest.
    """

    fresh = subprocess.run(
        [
            sys.executable,
            "-c",
            "from importlib import metadata; "
            "print(metadata.distribution('policyengine').locate_file(''))",
        ],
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
original_path = sys.path
path = list(sys.path)

def check_tros(*, strict, pending_core_countries=frozenset()):
    helper = find_spec("generate_trace_tros")
    assert helper.origin == str(Path(scripts_dir, "generate_trace_tros.py")), helper.origin
    sys.path = ["rebound by callback"]
    return 0

bundle._check_tros = check_tros
assert bundle.main(["check", "--include-tros"]) == 0
assert sys.path is original_path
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


@pytest.mark.parametrize("command", ["generate", "check"])
@pytest.mark.parametrize(
    "foreign_cached", [False, True], ids=["cold", "foreign-cached"]
)
def test_bundle_tros_use_the_checkouts_runtime(tmp_path, command, foreign_cached):
    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(SCRIPTS_DIR / "bundle.py", scripts / "bundle.py")
    (scripts / "generate_bundle_artifacts.py").write_text(
        "def generate(*, check): return 0\n"
        "def load_bundle_manifest(): return {}\n"
        "def validate_bundle_measurements(*args, **kwargs): pass\n"
        "def validate_dataset_overlays(*args, **kwargs): pass\n"
    )
    (scripts / "generate_trace_tros.py").write_text(
        "from pathlib import Path\n"
        "from policyengine import BUNDLE\n"
        "def generated_tros(*, strict, pending_core_countries=frozenset()):\n"
        "    yield Path(__file__).with_name('sidecar'), BUNDLE\n"
        "def regenerate_all(*, strict):\n"
        "    for path, payload in generated_tros(strict=strict):\n"
        "        path.write_bytes(payload)\n"
        "    return [path], []\n"
    )
    foreign_src = tmp_path / "installed"
    for src, marker in [(checkout / "src", "checkout"), (foreign_src, "foreign")]:
        package = src / "policyengine"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text(f"BUNDLE = b'{marker}'\n")
    sidecar = scripts / "sidecar"
    if command == "check":
        sidecar.write_bytes(b"checkout")

    code = """
from importlib.util import module_from_spec, spec_from_file_location
import sys

entry, foreign_src, command, foreign_cached = sys.argv[1:]
sys.path.insert(0, foreign_src)
if foreign_cached == "True":
    import policyengine
    assert policyengine.BUNDLE == b"foreign"

spec = spec_from_file_location("file_path_bundle", entry)
bundle = module_from_spec(spec)
spec.loader.exec_module(bundle)
path, entries = sys.path, sys.path[:]
if foreign_cached == "True":
    try:
        bundle.main([command, "--include-tros"])
    except SystemExit as error:
        assert error.code == 2
    else:
        raise AssertionError("accepted a foreign cached runtime")
    assert sys.modules["policyengine"] is policyengine
else:
    assert bundle.main([command, "--include-tros"]) == 0
    assert sys.modules["policyengine"].BUNDLE == b"checkout"
assert sys.path is path and sys.path == entries
assert "generate_trace_tros" not in sys.modules
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            code,
            str(scripts / "bundle.py"),
            str(foreign_src),
            command,
            str(foreign_cached),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    if foreign_cached:
        assert "policyengine is already loaded from outside this checkout" in (
            result.stderr
        )
    if foreign_cached and command == "generate":
        assert not sidecar.exists()
    else:
        assert sidecar.read_bytes() == b"checkout"


@pytest.mark.parametrize(
    "argv",
    [
        ["certify-data", "--country", "uk", "--manifest-uri", "fixture"],
        [
            "check-compatibility",
            "--country",
            "uk",
            "--manifest-uri",
            "fixture",
            "--model-version",
            "1.0.0",
            "--work-dir",
            "tmp",
            "--output",
            "out",
        ],  # fmt: skip
        [
            "development-manifest",
            "--country-wheel",
            "fixture",
            "--calculator-wheel",
            "fixture",
            "--output",
            "out",
        ],  # fmt: skip
        ["set-spm", "--forecast-content-sha256", "fixture", "--scenario", "fixture"],
    ],
    ids=["certify-data", "check-compatibility", "development-manifest", "set-spm"],
)
def test_other_runtime_bundle_commands_select_checkout(argv, tmp_path, monkeypatch):
    from scripts import bundle

    foreign_src = tmp_path / "installed"
    monkeypatch.syspath_prepend(str(foreign_src))
    path, entries = sys.path, sys.path[:]

    def check_runtime_path(args):
        assert sys.path[:2] == [str(SCRIPTS_DIR), SRC]
        return 0

    command = argv[0].replace("-", "_")
    monkeypatch.setattr(bundle, f"_{command}", check_runtime_path)
    assert bundle.main(argv) == 0
    assert sys.path is path and sys.path == entries


def _cache_script(monkeypatch, name, directory):
    spec = spec_from_file_location(name, directory / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("name", "argv", "first_operation"),
    [
        ("prepare_package_bundle_update", ["--uk", "1.0.0"], "load_bundle_manifest"),
        (
            "certify_data_release",
            ["--country", "uk", "--manifest-uri", "fixture"],
            "certify_data_release",
        ),
    ],
)
def test_standalone_bundle_writers_refuse_foreign_artifact_helper(
    monkeypatch, tmp_path, capsys, name, argv, first_operation
):
    helper = ModuleType("generate_bundle_artifacts")
    helper.__file__ = str(tmp_path / "generate_bundle_artifacts.py")
    helper.REPO_ROOT = tmp_path
    helper.BUNDLE_MANIFEST = tmp_path / "manifest.json"

    def unexpected_work(*args, **kwargs):
        pytest.fail("Started bundle work with a foreign helper")

    helper.generate = helper.load_bundle_manifest = helper.write_bundle_manifest = (
        unexpected_work
    )
    monkeypatch.setitem(sys.modules, helper.__name__, helper)
    script = _cache_script(monkeypatch, name, SCRIPTS_DIR)
    monkeypatch.setattr(script, first_operation, unexpected_work)

    with pytest.raises(SystemExit) as error:
        script.main(argv)
    assert error.value.code == 2
    assert "generate_bundle_artifacts must come from this checkout" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("foreign_generator", "cached_dependency"),
    [(True, True), (False, True), (False, False)],
    ids=["foreign-generator", "local-generator", "evicted-dependency"],
)
def test_bundle_main_replaces_a_cached_foreign_tro_helper(
    tmp_path, monkeypatch, foreign_generator, cached_dependency
):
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

    other_scripts = tmp_path / "other" / "scripts"
    other_scripts.mkdir(parents=True)
    for filename in ("release_lock.py", "generate_trace_tros.py"):
        shutil.copyfile(SCRIPTS_DIR / filename, other_scripts / filename)
    monkeypatch.syspath_prepend(str(other_scripts))
    release_lock = _cache_script(monkeypatch, "release_lock", other_scripts)
    generator = _cache_script(
        monkeypatch,
        "generate_trace_tros",
        other_scripts if foreign_generator else SCRIPTS_DIR,
    )
    if not cached_dependency:
        monkeypatch.delitem(sys.modules, "release_lock")
    path, entries = sys.path, sys.path[:]

    with pytest.raises(RuntimeError) as error:
        bundle.main(["check", "--include-tros"])

    assert error.value is stopped
    assert sys.path is path and sys.path == entries
    assert sys.modules["generate_trace_tros"] is generator
    if cached_dependency:
        assert sys.modules["release_lock"] is release_lock
    else:
        assert "release_lock" not in sys.modules
    assert invoked == [
        SCRIPTS_DIR / "generate_trace_tros.py",
        SCRIPTS_DIR / "release_lock.py",
    ]


def test_bundle_main_uses_local_artifacts_for_a_cached_package_updater(
    tmp_path, monkeypatch
):
    from scripts import bundle

    other = tmp_path / "other"
    for filename in (
        "scripts/generate_bundle_artifacts.py",
        "src/policyengine/provenance/bundle_validation.py",
    ):
        target = other / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(CHECKOUT / filename, target)

    invoked = []
    stopped = RuntimeError("Stop before writing the bundle")

    def stop_on_manifest_load(module):
        def load():
            invoked.append(Path(module.__file__).resolve())
            raise stopped

        monkeypatch.setattr(module, "load_bundle_manifest", load)

    artifacts_name = "generate_bundle_artifacts"
    updater_name = "prepare_package_bundle_update"
    local_artifacts = _cache_script(monkeypatch, artifacts_name, SCRIPTS_DIR)
    stop_on_manifest_load(local_artifacts)
    foreign_artifacts = _cache_script(monkeypatch, artifacts_name, other / "scripts")
    stop_on_manifest_load(foreign_artifacts)
    updater = _cache_script(monkeypatch, updater_name, SCRIPTS_DIR)
    monkeypatch.setitem(sys.modules, artifacts_name, local_artifacts)

    with pytest.raises(RuntimeError) as error:
        bundle.main(["update-packages", "--uk", "1.0.0"])

    assert error.value is stopped
    assert invoked == [SCRIPTS_DIR / f"{artifacts_name}.py"]
    assert sys.modules[artifacts_name] is local_artifacts
    assert sys.modules[updater_name] is updater


@pytest.fixture
def overlapping_calls(monkeypatch):
    ready = [Event(), Event()]
    release = [Event(), Event()]
    next_call = iter(range(2))

    def pause():
        index = next(next_call)
        ready[index].set()
        assert release[index].wait(30)

    def run(first, second, second_module, lock_name):
        lock = getattr(second_module, lock_name)

        class ObservedLock:
            def __enter__(self):
                if not lock.acquire(blocking=False):
                    # A holds the lock. Let it finish even though B cannot
                    # reach the callback yet.
                    ready[1].set()
                    lock.acquire()

            def __exit__(self, *exc):
                lock.release()

        monkeypatch.setattr(second_module, lock_name, ObservedLock())

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_call = pool.submit(first)
            try:
                assert ready[0].wait(30)
                second_call = pool.submit(second)
                assert ready[1].wait(30)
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

    alias = _cache_script(monkeypatch, "bundle", SCRIPTS_DIR)
    pause, run = overlapping_calls

    def check(args):
        pause()
        return 0

    monkeypatch.setattr(bundle, "_check", check)
    monkeypatch.setattr(alias, "_check", check)
    monkeypatch.setattr(sys, "path", [*sys.path, str(SCRIPTS_DIR)])
    name = "generate_trace_tros"
    sentinel = ModuleType(name)
    sentinel.__file__ = str(SCRIPTS_DIR.parent / "other" / f"{name}.py")
    monkeypatch.setitem(sys.modules, name, sentinel)
    path, entries = sys.path, sys.path[:]

    calls = run(
        lambda: bundle.main(["check"]),
        lambda: alias.main(["check"]),
        alias,
        "_COMMAND_IMPORT_LOCK",
    )

    assert [call.result() for call in calls] == [0, 0]
    assert sys.path is path and sys.path == entries
    assert sys.modules.get(name) is sentinel


def test_overlapping_vector_builds_restore_the_import_state(
    monkeypatch, overlapping_calls
):
    from scripts import generate_ordered_scenario_vectors as generator

    alias = _cache_script(monkeypatch, "generate_ordered_scenario_vectors", SCRIPTS_DIR)
    pause, run = overlapping_calls
    build = generator._build_vectors

    def build_after_pause(modifiers):
        pause()
        return build(modifiers)

    monkeypatch.setattr(generator, "_build_vectors", build_after_pause)
    monkeypatch.setattr(alias, "_build_vectors", build_after_pause)
    name = "tests.ordered_receipt_modifiers"
    sentinel = ModuleType(name)
    monkeypatch.setitem(sys.modules, name, sentinel)
    path, entries = sys.path, sys.path[:]
    expected = json.loads(generator.PATH.read_bytes())

    calls = run(
        generator.build_vectors, alias.build_vectors, alias, "_MODIFIER_IMPORT_LOCK"
    )

    assert sys.path is path and sys.path == entries
    assert ([call.exception() for call in calls], sys.modules.get(name)) == (
        [None, None],
        sentinel,
    )
    assert all(call.result() == expected for call in calls)


@pytest.mark.parametrize("script", ["bundle", "generate_ordered_scenario_vectors"])
def test_maintenance_entry_points_restore_import_state_after_reentry(script):
    code = """
import importlib
import json
import sys
from types import ModuleType

name = sys.argv[1]
script = importlib.import_module(f"scripts.{name}")
if name == "bundle":
    def call():
        return script.main(["check"])

    def build(args):
        return 0

    callback = "_check"
    key = "generate_trace_tros"
    expected = 0
else:
    call = script.build_vectors
    build = script._build_vectors
    callback = "_build_vectors"
    key = "tests.ordered_receipt_modifiers"
    expected = json.loads(script.PATH.read_bytes())

results = []
entered = False

def reenter(*args):
    global entered
    if not entered:
        entered = True
        original = sys.modules.get(key)
        path, entries = sys.path, sys.path[:]
        results.append(call())
        assert sys.modules.get(key) is original
        assert sys.path is path and sys.path == entries
    elif name == "bundle":
        sys.modules[key] = ModuleType(key)
    return build(*args)

setattr(script, callback, reenter)
sentinel = sys.modules[key] = ModuleType(key)
path, entries = sys.path, sys.path[:]
results.append(call())
assert results == [expected, expected]
assert sys.modules[key] is sentinel
assert sys.path is path and sys.path == entries
"""
    result = subprocess.run(
        [sys.executable, "-c", code, script],
        cwd=CHECKOUT,
        env={**os.environ, SKIP_COUNTRY_IMPORTS: "1"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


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
    ("name", "module_name"),
    [
        ("generate_ordered_scenario_vectors", "ordered_scenario"),
        ("generate_receipt_schemas", "ordered_scenario"),
        ("generate_receipt_schemas", "receipt"),
    ],
)
def test_artifact_generator_rejects_bound_foreign_provenance(
    monkeypatch, tmp_path, name, module_name
):
    from policyengine import provenance

    def foreign_builder(*args, **kwargs):
        pytest.fail("the generator invoked a builder from another checkout")

    class ForeignSchema:
        json_schema = staticmethod(foreign_builder)

    module = ModuleType(f"policyengine.provenance.{module_name}")
    module.__file__ = str(tmp_path / f"{module_name}.py")
    module.build_ordered_scenario = foreign_builder
    module.OrderedScenarioPlan = module.ExecutionReceipt = ForeignSchema
    with monkeypatch.context() as foreign:
        foreign.setattr(provenance, module_name, module)
        foreign.setitem(sys.modules, module.__name__, module)
        script = _cache_script(monkeypatch, name, SCRIPTS_DIR)

    # The cache is local again, but the generator still holds the foreign APIs.
    monkeypatch.setattr(sys, "argv", [name, "--check"])
    with pytest.raises(ValueError, match="imported from outside this checkout"):
        script.main()


@pytest.mark.parametrize(
    "arguments",
    [
        ("-S", "scripts/bundle.py", "check"),
        ("scripts/certify_data_release.py", "--help"),
        ("scripts/generate_ordered_scenario_vectors.py", "--check"),
        ("scripts/generate_receipt_schemas.py", "--check"),
    ],
)
def test_maintenance_entry_points_smoke(arguments):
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
