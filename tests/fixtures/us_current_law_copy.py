"""The two simulations a US reform run holds: its own and its current-law copy."""


def loaded_current_law_copy_and_reform(loaded: list) -> tuple:
    """Check which simulations a US reform run loaded its dataset into.

    ``loaded`` holds the country simulations ``_build_simulation_from_dataset``
    filled, in order. A policyengine-us release whose constructor builds the
    current-law copy has the run fill that copy first, then the run's own
    simulation. On a release whose constructor builds none, the run fills
    only its own, and core makes the copy from it, with its inputs, when the
    copy is first read (here, if no formula read it).

    Returns the copy and the run's own simulation.
    """
    reform = loaded[-1]
    current_law_copy = reform.baseline
    assert current_law_copy is not None
    assert current_law_copy is not reform
    built_by_constructor = reform._current_law_source().assigned
    expected = [current_law_copy, reform] if built_by_constructor else [reform]
    assert [id(simulation) for simulation in loaded] == [
        id(simulation) for simulation in expected
    ]
    return current_law_copy, reform
