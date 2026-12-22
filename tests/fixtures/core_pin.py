"""The policyengine-core version that ``pyproject.toml`` pins."""

import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
#: The extras that install a country model, and so pin policyengine-core.
CORE_EXTRAS = ("models", "uk", "us", "dev")


def pinned_core_version(pyproject_text: str | None = None) -> str:
    """The one core version all of ``CORE_EXTRAS`` pin exactly.

    Fails if one of them has no exact pin, has a second core requirement or
    pins core only in some environments, or if two pin different versions.
    """
    if pyproject_text is None:
        pyproject_text = PYPROJECT.read_text()
    extras = tomllib.loads(pyproject_text)["project"]["optional-dependencies"]
    versions = {}
    for extra in CORE_EXTRAS:
        (core,) = [
            requirement
            for requirement in map(Requirement, extras[extra])
            if canonicalize_name(requirement.name) == "policyengine-core"
        ]
        assert core.marker is None, f"{extra}: {core}"
        (pin,) = core.specifier
        assert pin.operator == "==" and "*" not in pin.version, f"{extra}: {core}"
        versions[extra] = str(Version(pin.version))
    assert len(set(versions.values())) == 1, versions
    return versions["models"]
