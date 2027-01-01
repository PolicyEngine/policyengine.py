"""Tests for the entities and basic inputs a model version publishes."""

import json
from types import SimpleNamespace

import pytest

from policyengine.core import Entity
from policyengine.tax_benefit_models.common.model_version import (
    MicrosimulationModelVersion,
)
from tests.fixtures.country_model_fixtures import make_empty_model_version


def _core_entity(
    key: str, plural: str, is_person: bool, is_root: bool | None = None
) -> SimpleNamespace:
    """A core entity stub; ``is_root=None`` leaves the flag out, as
    policyengine-core before root entities does."""
    entity = SimpleNamespace(
        key=key,
        plural=plural,
        is_person=is_person,
        label=key.title(),
        doc=f"The {key} entity.",
    )
    if is_root is not None:
        entity.is_root = is_root
    return entity


def test_populate_entities_records_key_plural_and_person_flag_in_order():
    model = make_empty_model_version()
    system = SimpleNamespace(
        entities=[
            _core_entity("person", "people", True),
            _core_entity("benunit", "benunits", False),
            _core_entity("household", "households", False),
        ],
        basic_inputs=["region", "employment_income", "age"],
    )

    MicrosimulationModelVersion._populate_entities(model, system)

    assert model.entities == [
        Entity(key="person", plural="people", is_person=True, is_root=False),
        Entity(key="benunit", plural="benunits", is_person=False, is_root=False),
        Entity(key="household", plural="households", is_person=False, is_root=False),
    ]
    assert model.basic_inputs == ["region", "employment_income", "age"]


def test_populate_entities_publishes_core_root_flags():
    # A root entity (policyengine-core's is_root), such as policyengine-uk's
    # firm entity, is published with core's own flags: a root, not a person.
    model = make_empty_model_version()
    system = SimpleNamespace(
        entities=[
            _core_entity("person", "people", True, is_root=False),
            _core_entity("benunit", "benunits", False, is_root=False),
            _core_entity("household", "households", False, is_root=False),
            _core_entity("firm", "firms", False, is_root=True),
        ],
        basic_inputs=[],
    )

    MicrosimulationModelVersion._populate_entities(model, system)

    assert model.entities == [
        Entity(key="person", plural="people", is_person=True, is_root=False),
        Entity(key="benunit", plural="benunits", is_person=False, is_root=False),
        Entity(key="household", plural="households", is_person=False, is_root=False),
        Entity(key="firm", plural="firms", is_person=False, is_root=True),
    ]


@pytest.mark.parametrize(
    ("entities", "message"),
    [
        (
            [
                _core_entity("person", "people", True),
                _core_entity("household", "households", False),
                _core_entity("firm", "firms", True),
            ],
            r"declares 2 person entities \(person, firm\)",
        ),
        (
            [_core_entity("household", "households", False)],
            r"declares 0 person entities \(none\)",
        ),
    ],
    ids=["two-persons", "no-person"],
)
def test_populate_entities_refuses_a_system_without_exactly_one_person(
    entities, message
):
    # A population without members declared as a plain entity (core marks
    # every plain Entity is_person) must be declared as a root entity instead.
    model = make_empty_model_version()
    system = SimpleNamespace(entities=entities, basic_inputs=[])

    with pytest.raises(ValueError, match=message):
        MicrosimulationModelVersion._populate_entities(model, system)
    with pytest.raises(ValueError, match=r"build_entity\(\.\.\., is_root=True\)"):
        MicrosimulationModelVersion._populate_entities(model, system)


def _real_core_entities(*, firm_is_root: bool) -> list:
    """policyengine-core entities: a household group, the person entity and a
    firm entity, declared as a root entity or as a plain Entity."""
    build_entity = pytest.importorskip("policyengine_core.entities").build_entity
    household = build_entity(
        key="household",
        plural="households",
        label="Household",
        doc="A household.",
        roles=[{"key": "member", "plural": "members", "label": "Member"}],
    )
    person = build_entity(
        key="person", plural="people", label="Person", doc="A person.", is_person=True
    )
    firm_flag = {"is_root": True} if firm_is_root else {"is_person": True}
    firm = build_entity(
        key="firm", plural="firms", label="Firm", doc="A firm.", **firm_flag
    )
    return [household, person, firm]


def _real_core_system(entities: list):
    TaxBenefitSystem = pytest.importorskip(
        "policyengine_core.taxbenefitsystems"
    ).TaxBenefitSystem
    return TaxBenefitSystem(entities)


def test_populate_entities_publishes_a_real_core_root_entity():
    # policyengine-core with root entities (PolicyEngine/policyengine-core#786).
    core_entities = pytest.importorskip("policyengine_core.entities")
    if not hasattr(core_entities, "RootEntity"):
        pytest.skip("the installed policyengine-core has no root entities")
    system = _real_core_system(_real_core_entities(firm_is_root=True))
    model = make_empty_model_version()

    MicrosimulationModelVersion._populate_entities(model, system)

    assert model.entities == [
        Entity(key="household", plural="households", is_person=False, is_root=False),
        Entity(key="person", plural="people", is_person=True, is_root=False),
        Entity(key="firm", plural="firms", is_person=False, is_root=True),
    ]


def test_populate_entities_refuses_a_real_core_firm_declared_as_a_plain_entity():
    # Any policyengine-core: a plain Entity is a person entity, so a firm
    # declared that way makes two persons and is refused. policyengine-core
    # with root entities (PolicyEngine/policyengine-core#786) refuses such a
    # system itself; an older core builds it, and policyengine.py refuses it.
    entities = _real_core_entities(firm_is_root=False)
    try:
        system = _real_core_system(entities)
    except ValueError as error:
        assert "exactly one person entity" in str(error)
        return
    assert [entity.key for entity in system.entities if entity.is_person] == [
        "person",
        "firm",
    ]
    model = make_empty_model_version()

    with pytest.raises(ValueError, match=r"declares 2 person entities"):
        MicrosimulationModelVersion._populate_entities(model, system)


def test_populate_entities_accepts_a_country_model_without_basic_inputs():
    model = make_empty_model_version()
    system = SimpleNamespace(
        entities=[_core_entity("person", "people", True)],
        basic_inputs=None,
    )

    MicrosimulationModelVersion._populate_entities(model, system)

    assert model.basic_inputs == []


def test_model_version_defaults_to_no_entities_or_basic_inputs():
    model = make_empty_model_version()

    assert model.entities == []
    assert model.basic_inputs == []


def test_entities_and_basic_inputs_round_trip_through_json():
    model = make_empty_model_version()
    model.entities = [Entity(key="person", plural="people", is_person=True)]
    model.basic_inputs = ["age"]

    payload = json.loads(model.model_dump_json(include={"entities", "basic_inputs"}))

    assert payload == {
        "entities": [
            {"key": "person", "plural": "people", "is_person": True, "is_root": False}
        ],
        "basic_inputs": ["age"],
    }
    restored_entities = [
        Entity.model_validate(entity) for entity in payload["entities"]
    ]
    assert restored_entities == model.entities


def test_an_entity_saved_before_root_entities_loads_as_not_a_root():
    entity = Entity.model_validate(
        {"key": "household", "plural": "households", "is_person": False}
    )

    assert entity.is_root is False


def test_country_models_publish_their_entities_and_basic_inputs(country_model):
    model = country_model.model_version
    country_system = country_model.core_system

    assert [
        (entity.key, entity.plural, entity.is_person, entity.is_root)
        for entity in model.entities
    ] == [
        (
            entity.key,
            entity.plural,
            bool(entity.is_person),
            bool(getattr(entity, "is_root", False)),
        )
        for entity in country_system.entities
    ]
    assert [entity.key for entity in model.entities if entity.is_person] == ["person"]
    assert model.basic_inputs == list(country_system.basic_inputs)
    assert model.basic_inputs, "Each country package declares basic inputs"
    assert all(name in model.variables_by_name for name in model.basic_inputs)
    entity_keys = {entity.key for entity in model.entities}
    assert {variable.entity for variable in model.variables} <= entity_keys


# Read from the country packages pinned in pyproject.toml, independently of
# how the model version derives them: (key, plural, is_person, is_root).
PINNED_ENTITIES = {
    "uk": [
        ("person", "people", True, False),
        ("benunit", "benunits", False, False),
        ("household", "households", False, False),
    ],
    "us": [
        ("household", "households", False, False),
        ("spm_unit", "spm_units", False, False),
        ("family", "families", False, False),
        ("tax_unit", "tax_units", False, False),
        ("marital_unit", "marital_units", False, False),
        ("person", "people", True, False),
    ],
}


def test_country_models_publish_their_pinned_entities(country_model):
    assert [
        (entity.key, entity.plural, entity.is_person, entity.is_root)
        for entity in country_model.model_version.entities
    ] == PINNED_ENTITIES[country_model.country_id]
    assert {"employment_income", "age"} <= set(country_model.model_version.basic_inputs)
