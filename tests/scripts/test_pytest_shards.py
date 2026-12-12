from pathlib import Path
import runpy

import pytest

partition = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/pytest-shards.py"))["partition"]


def test_partition_never_omits_a_new_folder_or_top_level_test():
    nodes = ["tests/test_root.py::test_a", "tests/new/test_future.py::test_b[x]",
             "tests/scripts/test_budget.py::test_cost", "tests/scripts/test_budget.py::test_second"]
    groups = partition(nodes, 2)
    assert sorted(n for group in groups for n in group) == sorted(nodes)
    assert groups == partition(list(reversed(nodes[:2])) + nodes[2:], 2)
    assert any(set(nodes[2:]) <= set(g) for g in groups)


def test_partition_rejects_incomplete_or_ambiguous_inputs():
    with pytest.raises(ValueError):
        partition(["x", "x"], 1)
    with pytest.raises(RuntimeError):
        partition(["one"], 2)
