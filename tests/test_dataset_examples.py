"""Examples should rely on the dataset constructor to load a file."""

import ast
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from policyengine.tax_benefit_models.uk import PolicyEngineUKDataset

ROOT = Path(__file__).resolve().parents[1]


def test_readme_dataset_loads_once(uk_test_dataset, tmp_path):
    readme = (ROOT / "README.md").read_text()
    snippet = next(
        block
        for block in re.findall(r"```python\n(.*?)```", readme, re.DOTALL)
        if "PolicyEngineUKDataset(" in block
    )
    path = tmp_path / "tiny.h5"
    uk_test_dataset.filepath = str(path)
    uk_test_dataset.save()
    snippet, substitutions = re.subn(
        r"filepath=.*?,", "filepath=fixture_path,", snippet
    )
    assert substitutions == 1

    namespace = {"fixture_path": str(path)}
    with patch.object(
        PolicyEngineUKDataset,
        "load",
        autospec=True,
        side_effect=PolicyEngineUKDataset.load,
    ) as load:
        exec(snippet, namespace)
    dataset = namespace["dataset"]
    load.assert_called_once_with(dataset)
    assert dataset.data is not None


@pytest.mark.parametrize(
    "example",
    ["income_bands_uk.py", "policy_change_uk.py", "speedtest_us_simulation.py"],
)
def test_example_does_not_reload_dataset(example):
    """Check the examples without running their full simulations."""
    tree = ast.parse((ROOT / "examples" / example).read_text())
    assert f"python examples/{example}" in ast.get_docstring(tree)
    constructors = {"PolicyEngineUKDataset", "PolicyEngineUSDataset"}
    has_file_dataset = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute):
            assert node.func.attr != "load", f"Redundant load on line {node.lineno}"
        elif isinstance(node.func, ast.Name) and node.func.id in constructors:
            keywords = {kw.arg for kw in node.keywords}
            if "filepath" in keywords and "data" not in keywords:
                has_file_dataset = True
    assert has_file_dataset, "Expected a dataset constructed with a filepath"
