"""Tests for the helper that reads the policyengine-core pin."""

import pytest

from tests.fixtures.core_pin import CORE_EXTRAS, pinned_core_version


def _pyproject(**changed: str) -> str:
    """A pyproject.toml whose extras all pin core 1.2.3, apart from ``changed``."""
    lines = ["[project.optional-dependencies]", 'plotting = ["plotly>=5.0.0"]']
    for extra in CORE_EXTRAS:
        lines.append(
            f"{extra} = [{changed.get(extra, repr('policyengine-core==1.2.3'))}]"
        )
    return "\n".join(lines)


@pytest.mark.parametrize(
    "requirement",
    [
        "'policyengine-core==1.2.3'",
        '"policyengine-core == 1.2.3"',
        '"PolicyEngine_Core==1.2.3"',
        '"policyengine-core==v1.2.3"',
        '"policyengine-core==1.2.3.0"',
        '"policyengine-core[foo]==1.2.3"',
        '"policyengine-core==1.2.3", # was "policyengine-core==1.2.2"\n',
    ],
)
def test_one_exact_pin_is_read_however_it_is_written(requirement):
    assert pinned_core_version(_pyproject(uk=requirement)) == "1.2.3"


@pytest.mark.parametrize("extra", CORE_EXTRAS)
@pytest.mark.parametrize(
    "requirement",
    [
        '"policyengine-uk==1.0.0"',
        '"policyengine-core"',
        '"policyengine-core>=1.2.3"',
        '"policyengine-core==1.2.*"',
        '"policyengine-core==1.2.3,<2"',
        '"policyengine-core==1.2.4"',
        '"policyengine-core==1.2.3", "PolicyEngine.Core==1.2.2"',
        "\"policyengine-core==1.2.3; python_version < '3.11'\"",
        "\"policyengine-core==1.2.3; python_version >= '3.11'\"",
        "\"policyengine-core==1.2.3; sys_platform == 'linux'\"",
    ],
)
def test_a_missing_loose_conditional_or_different_pin_fails(extra, requirement):
    with pytest.raises((AssertionError, ValueError)):
        pinned_core_version(_pyproject(**{extra: requirement}))
