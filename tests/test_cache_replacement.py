from unittest.mock import Mock

from hypothesis import given
from hypothesis import strategies as st

from policyengine.core.cache import LRUCache


def test_replacement_refreshes_recency_at_capacity():
    cache = LRUCache[object](max_size=2)
    replacement, third = object(), object()

    cache.add("A", object())
    cache.add("B", object())
    cache.add("A", replacement)
    assert len(cache) == 2
    cache.add("C", third)

    assert len(cache) == 2
    assert cache.get("B") is None
    assert cache.get("A") is replacement
    assert cache.get("C") is third


@given(st.lists(st.integers(), min_size=1, max_size=10))
def test_repeated_replacements_keep_one_entry_until_clear(values):
    cache = LRUCache[int](max_size=2)
    cache.add("A", 1)
    for value in [*values, 0]:
        cache.add("A", value)
        assert len(cache) == 1
        assert cache.get("A") == value

    cache.clear()
    assert len(cache) == 0
    assert cache.get("A") is None


def test_each_add_checks_memory(monkeypatch):
    cache = LRUCache[str](max_size=2)
    check = Mock()
    monkeypatch.setattr(cache, "_check_memory_usage", check)

    cache.add("A", "old")
    check.assert_called_once_with()
    check.reset_mock()
    cache.add("A", "new")
    check.assert_called_once_with()
    assert cache.get("A") == "new"
