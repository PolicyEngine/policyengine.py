"""Check the state-assignment classification against the bundled US model."""

import ast
import dis
from collections import Counter
from functools import cache
from hashlib import sha256
from importlib import import_module
from inspect import getsource
from pathlib import Path
from textwrap import dedent
from types import CodeType, FunctionType, ModuleType

import pytest

pytest.importorskip("policyengine_us")

from policyengine_us.model_api import STATES, add  # noqa: E402
from policyengine_us.system import (  # noqa: E402
    COUNTRY_DIR,
    CountryTaxBenefitSystem,
    system,
)

from policyengine.tax_benefit_models.us._state_classification import (  # noqa: E402
    STATE_ASSIGNMENT_FIXED_OBSERVATIONS,
    STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES,
    STATE_ASSIGNMENT_OVERRIDES,
    STATE_ASSIGNMENT_PROVIDER_INPUTS,
    STATE_ASSIGNMENT_STRUCTURAL_DEPENDENCIES,
)
from policyengine.tax_benefit_models.us.flat_file import (  # noqa: E402
    DERIVED_FROM_STATE,
    LOCAL_GEOGRAPHY,
    RECORDED_LOCATIONS,
    STATE_LABELS,
)

# Source declaration inventories from policyengine-us 2.2.2. Record the
# sorted variable-name digests rather than duplicating thousands of names.
# Formula bodies and effective dates can change without changing either digest.
_VARIABLE_DECLARATIONS = (
    5158,
    "6383fd95fa37ca5f70145b599c39ae99444edde2bac8f12d3c502d25e2402c52",
)
_REFORM_ONLY_DECLARATIONS = (
    184,
    "b0c184fe4085a3ca1c6759e3e9cf8e2a00fc35d7526da0c18f8f91b5b0a365c0",
)

# Single-return form inventories (source declarations, including reforms).
_RECOGNIZED_RETURN_FORMS = (
    82,
    "bc849ec2d7abab418da7045b9478d82a74d0bd8a32ba0dcfe29bd5011e43709c",
)
_OTHER_RETURN_FORMS = (
    216,
    "3de546326e112740a8c1b35637f484cac97ce984528c83c22464b457ca075dae",
)

# Class factories are outside the source class declarations.
_STATE_FLAGS = frozenset(
    """
    AK AL AR AZ CA CO CT DC DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI
    MN MO MS MT NC ND NE NH NJ NM NV NY OH OK OR PA PR RI SC SD TN TX UT
    VA VI VT WA WI WV WY
    """.split()
)
_MFS_FORMULAS = {
    f"{state}_{component}"
    for state in ("ar", "de", "ia", "ky", "ms", "mt")
    for component in ("standard_deduction", "itemized_deductions", "taxable_income")
} | {"ar_agi", "dc_taxable_income", "de_agi", "ia_agi"}
_SPM_FORMULAS = {
    "is_spm_independent_minor_role",
    "spm_measurement_adults",
    "spm_measurement_children",
    "spm_unit_geographic_adjustment",
    "spm_unit_reference_spm_threshold",
    "spm_unit_spm_threshold",
    "spm_unit_spm_threshold_housing_portion",
    "spm_unit_unadjusted_spm_threshold",
}
_STATE_IDENTIFIERS = set(_STATE_FLAGS) | {
    "spm_unit_state_fips",
    "state_code",
    "state_code_str",
    "state_fips",
    "state_group",
    "state_group_str",
    "state_name",
    "tax_unit_state",
}


def _declared_formulas(path):
    names = set()
    for file in path.rglob("*.py"):
        if path.name == "variables" and file.name == "__init__.py":
            continue
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ClassDef) or not any(
                isinstance(base, ast.Name) and base.id == "Variable"
                for base in node.bases
            ):
                continue
            for statement in node.body:
                if isinstance(statement, ast.FunctionDef) and (
                    statement.name.startswith("formula")
                ):
                    names.add(node.name)
                if isinstance(statement, ast.Assign) and any(
                    isinstance(target, ast.Name)
                    and (
                        target.id.startswith("formula")
                        or target.id in {"adds", "subtracts"}
                    )
                    for target in statement.targets
                ):
                    if not (
                        isinstance(statement.value, ast.Constant)
                        and statement.value.value is None
                    ):
                        names.add(node.name)
    return names


def _name_digest(names):
    return len(names), sha256("\n".join(sorted(names)).encode()).hexdigest()


def test_bundled_formula_inventory_is_classified():
    declared = _declared_formulas(COUNTRY_DIR / "variables")
    reform_only = _declared_formulas(COUNTRY_DIR / "reforms") - declared
    generated = _STATE_FLAGS | _MFS_FORMULAS | _SPM_FORMULAS
    live = {
        name
        for name, variable in system.variables.items()
        if not variable.is_input_variable()
    }

    assert not live - declared - reform_only - generated, (
        "Classify newly registered formula variables before updating the model pin",
        sorted(live - declared - reform_only - generated),
    )
    assert set(STATES) == _STATE_FLAGS
    assert generated <= live
    assert _name_digest(declared) == _VARIABLE_DECLARATIONS
    assert _name_digest(reform_only) == _REFORM_ONLY_DECLARATIONS


def _audit_module(name):
    return name.split(".", 1)[0] in {"policyengine_us", "spm_calculator"}


def _formula_references(formula):
    """Collect potential references through functions supplied by the model.

    A literal matching a registered variable is conservatively treated as a
    read. Follow model-defined helpers without calling them or evaluating a
    formula. Nested code shares the outer function's module globals.
    Relative local imports and dynamically constructed references can escape
    this static trace.
    """
    strings = set()
    helpers = set()
    seen_functions = set()
    seen_modules = set()

    def visit(value, names):
        if isinstance(value, str):
            strings.add(value)
        elif isinstance(value, (tuple, list, set, frozenset)):
            for item in value:
                visit(item, names)
        elif isinstance(value, dict):
            for item in (*value.keys(), *value.values()):
                visit(item, names)
        elif isinstance(value, ModuleType) and _audit_module(value.__name__):
            if (value, names) in seen_modules:
                return
            seen_modules.add((value, names))
            for name in names:
                visit(vars(value).get(name), names)
        elif isinstance(value, FunctionType) and (
            _audit_module(value.__module__)
            or Path(value.__code__.co_filename).is_relative_to(COUNTRY_DIR)
        ):
            visit_function(value)

    def visit_code(code, globals_):
        for constant in code.co_consts:
            if isinstance(constant, CodeType):
                visit_code(constant, globals_)
            else:
                visit(constant, code.co_names)
        for name in code.co_names:
            if name in globals_:
                visit(globals_[name], code.co_names)
        for instruction in dis.get_instructions(code):
            if instruction.opname == "IMPORT_NAME" and _audit_module(
                instruction.argval
            ):
                visit(import_module(instruction.argval), code.co_names)

    def visit_function(function):
        if function in seen_functions:
            return
        seen_functions.add(function)
        if function is not formula:
            helpers.add(function.__name__)
        visit_code(function.__code__, function.__globals__)
        visit(function.__defaults__, function.__code__.co_names)
        visit(function.__kwdefaults__, function.__code__.co_names)
        for cell in function.__closure__ or ():
            visit(cell.cell_contents, function.__code__.co_names)

    visit_function(formula)
    return strings, helpers


def _variable_references(variable):
    references = {variable.defined_for}
    for terms in (variable.adds, variable.subtracts):
        if isinstance(terms, str):
            references.add(terms)
        elif terms is not None:
            references.update(terms)
    for formula in variable.formulas.values():
        references.update(_formula_references(formula)[0])
    return references & system.variables.keys()


def _transitive_references(name):
    collected = set()
    pending = [name]
    while pending:
        references = _variable_references(system.variables[pending.pop()])
        pending.extend(references - collected - _STATE_IDENTIFIERS)
        collected.update(references)
    return collected


def test_state_assignment_overrides_are_audited_transitively():
    assert STATE_ASSIGNMENT_OVERRIDES.keys() == (
        STATE_ASSIGNMENT_PROVIDER_INPUTS.keys()
        | STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES.keys()
    )
    for name, direct_inputs in STATE_ASSIGNMENT_STRUCTURAL_DEPENDENCIES.items():
        assert _variable_references(system.variables[name]) == direct_inputs
        dependencies = _transitive_references(name)
        assert not dependencies & _STATE_IDENTIFIERS, (name, dependencies)
        leaves = dependencies - STATE_ASSIGNMENT_OVERRIDE_DEPENDENCIES.keys()
        for dependency in leaves:
            variable = system.variables[dependency]
            assert variable.is_input_variable(), (name, dependency)
            assert variable.defined_for is None, (name, dependency)

    # Explicit provider values describe the care location even when the
    # fallback formula uses the assigned household's state or county.
    assert STATE_ASSIGNMENT_PROVIDER_INPUTS.keys() == {
        "il_ccap_county_group",
        "ks_ccap_rate_group",
        "or_erdc_provider_area",
        "sd_cca_region",
        "wa_wccc_center_region",
    }
    assert system.variables["or_erdc_provider_area"].is_input_variable()
    for name in STATE_ASSIGNMENT_PROVIDER_INPUTS.keys() - {"or_erdc_provider_area"}:
        assert _transitive_references(name) & _STATE_IDENTIFIERS


def _name(node, expected):
    return isinstance(node, ast.Name) and node.id == expected


def _literal_names(node):
    if isinstance(node, ast.List) and all(
        isinstance(item, ast.Constant) and isinstance(item.value, str)
        for item in node.elts
    ):
        return tuple(item.value for item in node.elts)
    return None


def _direct_call(node, entity, period):
    if not isinstance(node, ast.Call) or len(node.args) != 2 or node.keywords:
        return None
    variable, time = node.args
    if not (
        isinstance(variable, ast.Constant)
        and isinstance(variable.value, str)
        and _name(time, period)
    ):
        return None
    if _name(node.func, entity):
        return ("pass", (), (variable.value,))
    if (
        isinstance(node.func, ast.Attribute)
        and _name(node.func.value, entity)
        and node.func.attr
        in {"household", "tax_unit", "spm_unit", "family", "marital_unit"}
    ):
        return ("pass", (node.func.attr,), (variable.value,))
    return None


def _formula_shape(function):
    body = function.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return None, "multi_statement"
    args = function.args.args
    if len(args) < 2:
        return None, "other_return"
    entity, period = args[0].arg, args[1].arg
    result = body[0].value
    direct = _direct_call(result, entity, period)
    if direct is not None:
        return direct, None
    if isinstance(result, ast.Call) and not result.keywords:
        if (
            _name(result.func, "add")
            and len(result.args) == 3
            and _name(result.args[0], entity)
            and _name(result.args[1], period)
            and (terms := _literal_names(result.args[2])) is not None
        ):
            return ("sum", (), terms), None
        if (
            isinstance(result.func, ast.Attribute)
            and _name(result.func.value, entity)
            and result.func.attr == "sum"
            and len(result.args) == 1
        ):
            members = result.args[0]
            if (
                isinstance(members, ast.Call)
                and not members.keywords
                and len(members.args) == 2
                and isinstance(members.func, ast.Attribute)
                and _name(members.func.value, entity)
                and members.func.attr == "members"
                and isinstance(members.args[0], ast.Constant)
                and isinstance(members.args[0].value, str)
                and _name(members.args[1], period)
            ):
                return ("member_sum", (), (members.args[0].value,)), None
    return None, "other_return"


def _single_return_inventory():
    # Pin the decision about every source-declared single-return formula,
    # including formulas outside the current default registry. This catches
    # a changed syntactic form even when a variable's name does not change.
    recognized, other = set(), set()
    for folder in ("variables", "reforms"):
        for file in (COUNTRY_DIR / folder).rglob("*.py"):
            tree = ast.parse(file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef) or not any(
                    isinstance(base, ast.Name) and base.id == "Variable"
                    for base in node.bases
                ):
                    continue
                for statement in node.body:
                    if not (
                        isinstance(statement, ast.FunctionDef)
                        and statement.name.startswith("formula")
                    ):
                        continue
                    shape, reason = _formula_shape(statement)
                    if reason == "multi_statement":
                        continue
                    name = (
                        f"{file.relative_to(COUNTRY_DIR).as_posix()}:"
                        f"{node.name}:{statement.name}"
                    )
                    if shape is None:
                        other.add(name)
                    else:
                        recognized.add(f"{name}:{shape!r}")
    return recognized, other


def test_single_return_formula_forms_are_classified():
    recognized, other = _single_return_inventory()
    assert _name_digest(recognized) == _RECOGNIZED_RETURN_FORMS
    assert _name_digest(other) == _OTHER_RETURN_FORMS


def _fixed_definition(variable):
    """Recognize fixed formulas without executing any model calculation."""
    if variable.defined_for is not None:
        return None, "defined_for"
    if variable.is_input_variable():
        return ("pure", ()), None
    if any(isinstance(terms, str) for terms in (variable.adds, variable.subtracts)):
        return None, "parameter_list"
    if variable.adds is not None or variable.subtracts is not None:
        if variable.formulas or any(
            terms is not None
            and (
                not isinstance(terms, list)
                or not all(isinstance(term, str) for term in terms)
            )
            for terms in (variable.adds, variable.subtracts)
        ):
            return None, "other_definition"
        return ("adds", tuple((variable.adds or []) + (variable.subtracts or []))), None
    shapes = []
    for formula in variable.formulas.values():
        function = ast.parse(dedent(getsource(formula))).body[0]
        assert isinstance(function, ast.FunctionDef), variable.name
        shape, reason = _formula_shape(function)
        if shape is None:
            return None, reason
        if shape[0] == "sum" and formula.__globals__.get("add") is not add:
            return None, "other_return"
        shapes.append(shape)
    if len(set(shapes)) != 1:
        return None, "other_return"
    kind, _, terms = shapes[0]
    return (kind, terms), None


def _classify_fixed_observations(variables):
    cleared = (
        set(STATE_LABELS)
        | set(LOCAL_GEOGRAPHY)
        | set(RECORDED_LOCATIONS)
        | DERIVED_FROM_STATE
        | set(STATES)
    )

    @cache
    def definition(name):
        variable = variables.get(name)
        if variable is None:
            return None, "missing"
        return _fixed_definition(variable)

    @cache
    def classify(name, path=()):
        if name in path:
            return None, "non_pure_component"
        shape, reason = definition(name)
        if shape is None:
            return None, reason
        if name in cleared or name.startswith("state_"):
            return None, "cleared_location"
        _, terms = shape
        for term in terms:
            component, why = classify(term, path + (name,))
            if component is None:
                if why == "cleared_location":
                    return None, why
                return None, "non_pure_component"
        return shape, None

    observed = {}
    counts = Counter()
    for name, variable in variables.items():
        if variable.is_input_variable():
            counts["input_variable"] += 1
            continue
        shape, reason = classify(name)
        if shape is None:
            counts[reason] += 1
            continue
        kind, terms = shape
        observed[name] = terms
        counts[f"keep_{kind}"] += 1
    return observed, counts


def test_every_bundled_fixed_observation_is_audited():
    # Do not use the mutable singleton or infer membership from named SNAP
    # readers: all fixed observations qualify, regardless of which outcome
    # reads them. Both missing and stale audit entries fail this comparison.
    variables = CountryTaxBenefitSystem().variables
    observed, counts = _classify_fixed_observations(variables)
    assert observed == STATE_ASSIGNMENT_FIXED_OBSERVATIONS, counts

    # Keep these separate from the reviewed provider and structural rules.
    assert not observed.keys() & STATE_ASSIGNMENT_PROVIDER_INPUTS.keys()
    assert not observed.keys() & STATE_ASSIGNMENT_STRUCTURAL_DEPENDENCIES.keys()
    assert "eitc" not in observed
    assert "spm_unit_state_fips" not in observed
    assert sum(counts.values()) == len(variables)
    assert counts["keep_adds"] == 33
    assert counts["keep_pass"] == 11
    assert counts["keep_sum"] == 4
    assert counts["keep_member_sum"] == 0


def test_state_audit_follows_model_helpers_and_variable_dependencies():
    rate = system.variables["employer_state_unemployment_tax_default_rate"]
    helper_names = set()
    for formula in rate.formulas.values():
        helper_names.update(_formula_references(formula)[1])
    assert "select_state_unemployment_tax_parameter" in helper_names
    assert "state_code_str" in _transitive_references(rate.name)
    assert "state_code_str" in _transitive_references(
        "employer_total_state_unemployment_tax"
    )
    assert rate.name not in STATE_ASSIGNMENT_OVERRIDES
