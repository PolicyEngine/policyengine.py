"""The policyengine-core version that ``pyproject.toml`` pins."""

import tomllib
from pathlib import Path

from packaging.requirements import Requirement

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
#: The extras that install a country model, and so pin policyengine-core.
CORE_EXTRAS = ("models", "uk", "us", "dev")


def pinned_core_version(pyproject_text: str | None = None) -> str:
    """The one core version all of ``CORE_EXTRAS`` pin exactly.

    Fails if one of them has no exact pin, or if two pin different versions.
    """
    if pyproject_text is None:
        pyproject_text = PYPROJECT.read_text()
    extras = tomllib.loads(pyproject_text)["project"]["optional-dependencies"]
    versions = {}
    for extra in CORE_EXTRAS:
        (core,) = [
            requirement
            for requirement in map(Requirement, extras[extra])
            if requirement.name == "policyengine-core"
        ]
        (pin,) = core.specifier
        assert pin.operator == "==" and "*" not in pin.version, f"{extra}: {core}"
        versions[extra] = pin.version
    assert len(set(versions.values())) == 1, versions
    return versions["models"]
