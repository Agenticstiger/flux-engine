# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The protected view of a sample: every refusal, every rule, and what the view must never show."""

from __future__ import annotations

import base64
import json
import re
from datetime import date
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from flux_engine.core.errors import FluxError
from flux_engine.sample import protect
from flux_engine.sample.protect import mask_text
from tests.sample.conftest import AS_OF, FIXTURES, contract, rows_of

pytestmark = pytest.mark.unit


def _policy_contract(
    columns: List[Dict[str, Any]],
    policy: Any,
    *,
    version: str = "0.7.7",
    port: str = "shelf",
) -> str:
    return contract(columns, version=version, expose_id=port, extra={"policy": policy})


def _masking(*rules: Dict[str, Any]) -> Dict[str, Any]:
    return {"privacy": {"masking": list(rules)}}


def _restrictions(*rules: Dict[str, Any]) -> Dict[str, Any]:
    return {"authz": {"columnRestrictions": list(rules)}}


def _filters(*rules: Dict[str, Any]) -> Dict[str, Any]:
    return {"authz": {"rowFilters": list(rules)}}


_TEXT = [{"name": "id", "type": "bigint", "required": True}, {"name": "t", "type": "string"}]


def _refused(sample: Callable[..., Any], text: str, code: str = "FLX-3415", **options: Any) -> str:
    options.setdefault("view", "protected")
    with pytest.raises(FluxError) as caught:
        sample(text, **options)
    assert caught.value.code.code == code, str(caught.value)
    return str(caught.value)


# ---------------------------------------------------------------------------
# One test per refusal
# ---------------------------------------------------------------------------


def test_flx_3415_an_unknown_masking_strategy(sample: Any) -> None:
    text = _policy_contract(_TEXT, _masking({"column": "t", "strategy": "scramble"}))
    message = _refused(sample, text)
    assert "shelf" in message and "privacy.masking[0]" in message


def test_flx_3415_k_anonymity_is_not_computable_per_row(sample: Any) -> None:
    text = _policy_contract(_TEXT, _masking({"column": "t", "strategy": "k_anonymity"}))
    assert "k_anonymity" in _refused(sample, text)


def test_flx_3415_a_masking_params_key_outside_the_four(sample: Any) -> None:
    rule = {"column": "t", "strategy": "mask", "params": {"keepFirst": 1, "salt": "literal"}}
    message = _refused(sample, _policy_contract(_TEXT, _masking(rule)))
    assert "params key" in message and "literal" not in message


@pytest.mark.parametrize("key", ["keepFirst", "keepLast"])
@pytest.mark.parametrize("value", [-1, 65, "2", True, None, [1]])
def test_flx_3415_a_keep_count_that_is_not_a_whole_number_from_0_to_the_bound(
    sample: Any, key: str, value: Any
) -> None:
    rule = {"column": "t", "strategy": "mask", "params": {key: value}}
    assert key in _refused(sample, _policy_contract(_TEXT, _masking(rule)))


@pytest.mark.parametrize("key", ["saltEnv", "keyEnv"])
def test_flx_3415_an_environment_name_that_is_not_text(sample: Any, key: str) -> None:
    rule = {"column": "t", "strategy": "hash", "params": {key: 7}}
    assert key in _refused(sample, _policy_contract(_TEXT, _masking(rule)))


def test_flx_3415_a_masking_rule_naming_a_column_the_port_lacks(sample: Any) -> None:
    text = _policy_contract(_TEXT, _masking({"column": "missing", "strategy": "hash"}))
    assert "missing" in _refused(sample, text)


def test_flx_3415_a_restriction_naming_a_column_the_port_lacks(sample: Any) -> None:
    rule = {"principal": "p", "columns": ["t", "missing"], "access": "deny"}
    assert "missing" in _refused(sample, _policy_contract(_TEXT, _restrictions(rule)))


def test_flx_3415_a_masking_rule_names_only_a_top_level_column(sample: Any) -> None:
    columns = [
        {"name": "id", "type": "bigint"},
        {"name": "box", "type": "struct", "fields": [{"name": "inner", "type": "string"}]},
    ]
    text = _policy_contract(columns, _masking({"column": "box.inner", "strategy": "hash"}))
    assert "box.inner" in _refused(sample, text)


@pytest.mark.parametrize("strategy", ["mask", "hash", "tokenize", "encrypt"])
@pytest.mark.parametrize("declared", ["bigint", "decimal(9,2)", "boolean", "date", "bytes"])
def test_flx_3415_a_masking_strategy_on_a_column_that_is_not_a_text_scalar(
    sample: Any, strategy: str, declared: str
) -> None:
    columns = [{"name": "n", "type": declared}]
    text = _policy_contract(columns, _masking({"column": "n", "strategy": strategy}))
    assert "not a text scalar" in _refused(sample, text)


@pytest.mark.parametrize("strategy", ["mask", "hash", "tokenize", "encrypt"])
def test_flx_3415_a_masking_strategy_on_a_struct_column(sample: Any, strategy: str) -> None:
    columns = [{"name": "box", "type": "struct", "fields": [{"name": "a", "type": "string"}]}]
    text = _policy_contract(columns, _masking({"column": "box", "strategy": strategy}))
    assert "not a text scalar" in _refused(sample, text)


@pytest.mark.parametrize("mask", ["last_four", "first_four"])
@pytest.mark.parametrize("declared", ["bigint", "date", "ARRAY<STRING>"])
def test_flx_3415_a_four_character_mask_on_a_column_that_is_not_a_text_scalar(
    sample: Any, mask: str, declared: str
) -> None:
    columns = [{"name": "n", "type": declared}]
    rule = {"principal": "p", "columns": ["n"], "access": "mask", "mask": mask}
    assert "not a text scalar" in _refused(sample, _policy_contract(columns, _restrictions(rule)))


def test_a_nullify_mask_is_computable_for_a_column_of_any_type(sample: Any) -> None:
    columns = [{"name": "n", "type": "bigint"}, {"name": "tags", "type": "ARRAY<STRING>"}]
    rule = {"principal": "p", "columns": ["n", "tags"], "access": "mask", "mask": "nullify"}
    document = sample(
        _policy_contract(columns, _restrictions(rule)),
        view="protected",
        principal="p",
        rows=5,
    )
    assert all(row == {"n": None, "tags": None} for row in rows_of(document))


def test_flx_3415_an_unknown_restriction_access(sample: Any) -> None:
    rule = {"principal": "p", "columns": ["t"], "access": "grant"}
    assert "access" in _refused(sample, _policy_contract(_TEXT, _restrictions(rule)))


def test_flx_3415_a_restriction_with_no_access(sample: Any) -> None:
    rule = {"principal": "p", "columns": ["t"]}
    assert "access" in _refused(sample, _policy_contract(_TEXT, _restrictions(rule)))


def test_flx_3415_an_unknown_restriction_mask(sample: Any) -> None:
    rule = {"principal": "p", "columns": ["t"], "access": "mask", "mask": "middle_two"}
    assert "mask" in _refused(sample, _policy_contract(_TEXT, _restrictions(rule)))


def test_flx_3415_access_mask_with_no_known_mask_kind(sample: Any) -> None:
    rule = {"principal": "p", "columns": ["t"], "access": "mask"}
    assert "no mask" in _refused(sample, _policy_contract(_TEXT, _restrictions(rule)))


def test_flx_3415_two_row_filters_for_one_principal(sample: Any) -> None:
    rules = [
        {"principal": "group:a", "where": "id > 1"},
        {"principal": "group:b", "where": "id > 2"},
        {"principal": "group:a", "where": "id > 3"},
    ]
    message = _refused(sample, _policy_contract(_TEXT, _filters(*rules)))
    assert "rowFilters[2]" in message and "rowFilters[0]" in message


@pytest.mark.parametrize("where", ["id >", "id > 1; DROP", "id > 1 -- c", "((id", "id ~ 1"])
def test_flx_3415_a_row_filter_that_does_not_parse(sample: Any, where: str) -> None:
    text = _policy_contract(_TEXT, _filters({"principal": "p", "where": where}))
    assert "rowFilters[0]" in _refused(sample, text)


def test_flx_3415_a_row_level_policy_that_does_not_parse(sample: Any) -> None:
    text = _policy_contract(_TEXT, {"privacy": {"rowLevelPolicy": {"expression": "id >"}}})
    assert "privacy.rowLevelPolicy" in _refused(sample, text)


@pytest.mark.parametrize(
    "expression",
    [
        "other.id > 1",
        "SUM(id) > 1",
        "COUNT(*) > 1",
        "ROW_NUMBER() OVER () = 1",
        "previous.id > 1",
        "nope > 1",
        "box = 1",
        "blob = blob",
        "id",
    ],
)
def test_flx_3415_a_predicate_with_a_link_an_aggregate_a_window_or_an_unknown_column(
    sample: Any, expression: str
) -> None:
    columns = [
        {"name": "id", "type": "bigint"},
        {"name": "box", "type": "struct", "fields": [{"name": "a", "type": "string"}]},
        {"name": "blob", "type": "bytes"},
    ]
    for policy in (
        _filters({"principal": "p", "where": expression}),
        {"privacy": {"rowLevelPolicy": {"expression": expression}}},
    ):
        _refused(sample, _policy_contract(columns, policy))


def test_flx_3415_an_unknown_sensitivity_on_a_column(sample: Any) -> None:
    columns = [{"name": "t", "type": "string", "sensitivity": "secret"}]
    message = _refused(sample, _policy_contract(columns, {}))
    assert "sensitivity of t" in message and "secret" not in message


def test_flx_3415_an_unknown_sensitivity_on_a_nested_member(sample: Any) -> None:
    columns = [
        {
            "name": "box",
            "type": "struct",
            "fields": [{"name": "a", "type": "string", "sensitivity": 5}],
        }
    ]
    assert "box.a" in _refused(sample, _policy_contract(columns, {}))


def test_flx_3415_an_unknown_sensitivity_on_an_input_stream(sample: Any) -> None:
    text = _stream_text(value_sensitivity={"moisture": "Secret"})
    assert "moisture" in _refused(sample, text)


def test_flx_3415_a_sensitivity_is_matched_exactly(sample: Any) -> None:
    columns = [{"name": "t", "type": "string", "sensitivity": "PII"}]
    _refused(sample, _policy_contract(columns, {}))


@pytest.mark.parametrize(
    "policy",
    [
        ["not", "a", "mapping"],
        {"privacy": ["x"]},
        {"authz": "x"},
        {"privacy": {"masking": {"column": "t"}}},
        {"privacy": {"masking": ["t"]}},
        {"privacy": {"masking": [{"column": 7, "strategy": "hash"}]}},
        {"privacy": {"masking": [{"column": "t"}]}},
        {"privacy": {"masking": [{"column": "t", "strategy": "hash", "params": ["x"]}]}},
        {"privacy": {"rowLevelPolicy": "id > 1"}},
        {"privacy": {"rowLevelPolicy": {"tags": {}}}},
        {"authz": {"columnRestrictions": "x"}},
        {"authz": {"columnRestrictions": [{"columns": ["t"], "access": "deny"}]}},
        {"authz": {"columnRestrictions": [{"principal": 5, "columns": ["t"], "access": "deny"}]}},
        {"authz": {"columnRestrictions": [{"principal": "p", "columns": "t", "access": "deny"}]}},
        {"authz": {"columnRestrictions": [{"principal": "p", "columns": [4], "access": "deny"}]}},
        {"authz": {"rowFilters": {"principal": "p"}}},
        {"authz": {"rowFilters": [{"principal": "p"}]}},
        {"authz": {"rowFilters": [{"where": "id > 1"}]}},
        {"authz": {"rowFilters": [{"principal": ["p"], "where": "id > 1"}]}},
    ],
)
def test_flx_3415_a_policy_value_of_the_wrong_shape(sample: Any, policy: Any) -> None:
    _refused(sample, _policy_contract(_TEXT, policy))


def test_flx_3415_is_raised_before_any_row_is_made(sample: Any) -> None:
    # This sample holds 2,000,000 cells, past the cells bound, which is checked before any row is
    # made as well; the policy is checked first, so the protected view reports its own refusal.
    columns = [{"name": f"c{i}", "type": "string"} for i in range(200)]
    text = _policy_contract(columns, _masking({"column": "c0", "strategy": "scramble"}))
    _refused(sample, text, rows=10_000)
    _refused(sample, text, code="FLX-3414", rows=10_000, view="as-produced")


def test_a_refusal_names_the_port_and_the_rule_and_never_a_value(sample: Any) -> None:
    secret = "do-not-echo-7f3e"
    rule = {"column": "t", "strategy": secret}
    message = _refused(sample, _policy_contract(_TEXT, _masking(rule), port="orders"))
    assert "orders: privacy.masking[0]" in message and secret not in message


def test_only_the_ports_sampled_are_checked(sample: Any) -> None:
    document = {
        "fluidVersion": "0.7.7",
        "exposes": [
            {
                "exposeId": "good",
                "contract": {"schema": _TEXT},
            },
            {
                "exposeId": "bad",
                "contract": {"schema": _TEXT},
                "policy": _masking({"column": "t", "strategy": "k_anonymity"}),
            },
        ],
    }
    text = json.dumps(document)
    assert "bad" in _refused(sample, text)
    shown = sample(text, view="protected", port="good", rows=2)
    assert [p["id"] for p in shown["ports"]] == ["good"]


def test_keys_fluid_defines_but_the_view_does_not_model_are_accepted_and_not_applied(
    sample: Any,
) -> None:
    policy = {
        "authn": "oidc",
        "classification": "Restricted",
        "agentPolicy": {"allowed": False},
        "labels": {"a": "b"},
        "tags": ["x"],
        "authz": {"readers": ["group:a"], "writers": ["group:b"], "tags": ["x"], "labels": {}},
        "privacy": {"labels": {"a": "b"}, "tags": ["y"]},
    }
    text = _policy_contract(_TEXT, policy)
    shown = sample(text, view="protected", rows=5)
    base = sample(text, rows=5)
    assert rows_of(shown) == rows_of(base)
    assert not any(c["changed"] for c in shown["ports"][0]["columns"])


@pytest.mark.parametrize(
    ("policy", "rule", "key"),
    [
        ({"authZ": {"readers": ["group:a"]}}, "policy", "authZ"),
        (
            {
                "authz": {
                    "columnRestriction": [{"principal": "p", "columns": ["t"], "access": "deny"}]
                }
            },
            "policy.authz",
            "columnRestriction",
        ),
        (
            {"privacy": {"maskings": [{"column": "t", "strategy": "hash"}]}},
            "policy.privacy",
            "maskings",
        ),
        (
            _masking({"column": "t", "strategy": "hash", "colum": "id"}),
            "privacy.masking[0]",
            "colum",
        ),
        (
            _restrictions(
                {"principal": "p", "columns": ["t"], "access": "deny", "maks": "nullify"}
            ),
            "authz.columnRestrictions[0]",
            "maks",
        ),
        (
            _filters({"principal": "p", "where": "id > 1", "were": "id > 2"}),
            "authz.rowFilters[0]",
            "were",
        ),
        (
            {"privacy": {"rowLevelPolicy": {"expression": "id > 1", "expresion": "id > 2"}}},
            "privacy.rowLevelPolicy",
            "expresion",
        ),
    ],
)
def test_a_policy_key_fluid_does_not_define_is_refused_rather_than_ignored(
    sample: Any, policy: Dict[str, Any], rule: str, key: str
) -> None:
    message = _refused(sample, _policy_contract(_TEXT, policy))
    assert rule in message and repr(key) in message


def test_a_refused_policy_key_is_named_safely_and_briefly(sample: Any) -> None:
    key = "x‮" + "k" * 500
    message = _refused(sample, _policy_contract(_TEXT, {"authz": {key: []}}))
    assert "‮" not in message and "k" * 100 not in message


_RELEASE_KEYS = {
    "contributorKey": ["id"],
    "sensitiveSums": "perturb",
    "perturbation": {"groupBy": ["id"], "secretEnv": "FLUID_DISTORTION_SAMPLE"},
}


def test_the_keys_that_steer_a_profile_release_change_no_value_a_row_shows(sample: Any) -> None:
    masked = {"privacy": {"masking": [{"column": "t", "strategy": "hash"}]}}
    steered = {"privacy": {**masked["privacy"], **_RELEASE_KEYS}}
    plain = sample(_policy_contract(_TEXT, masked), rows=40, view="protected")
    kept = sample(_policy_contract(_TEXT, steered), rows=40, view="protected")
    assert rows_of(kept) == rows_of(plain)
    assert all(row["t"] is None or len(row["t"]) == 64 for row in rows_of(kept))


@pytest.mark.parametrize("key", sorted(_RELEASE_KEYS))
def test_a_release_key_beside_a_misspelt_privacy_key_still_refuses_the_misspelling(
    sample: Any, key: str
) -> None:
    policy = {"privacy": {key: _RELEASE_KEYS[key], "maskings": []}}
    message = _refused(sample, _policy_contract(_TEXT, policy))
    assert "policy.privacy" in message and repr("maskings") in message


def test_the_policy_keys_the_view_accepts_are_the_keys_fluid_defines() -> None:
    import glob
    import os

    import flux_spec

    from flux_engine.sample import protect

    def resolve(node: Any, root: Dict[str, Any]) -> Any:
        while isinstance(node, dict) and str(node.get("$ref", "")).startswith("#/"):
            target: Any = root
            for part in node["$ref"][2:].split("/"):
                target = target[part]
            node = target
        return node

    def keys(node: Any, root: Dict[str, Any]) -> set:
        node = resolve(node, root)
        if "items" in node:
            node = resolve(node["items"], root)
        return set(node.get("properties", {}))

    def child(node: Any, root: Dict[str, Any], name: str) -> Any:
        node = resolve(node, root)
        if "items" in node:
            node = resolve(node["items"], root)
        return node["properties"].get(name, {})

    found: Dict[str, set] = {name: set() for name in protect._POLICY_KEYS_BY_RULE}
    pattern = os.path.join(
        os.path.dirname(flux_spec.__file__), "data", "vendor", "fluid*", "*.json"
    )
    schemas = sorted(glob.glob(pattern))
    assert schemas
    for path in schemas:
        with open(path, encoding="utf-8") as handle:
            root = json.load(handle)
        policy = root.get("$defs", {}).get("exposePolicy")
        if policy is None:
            continue
        privacy = child(policy, root, "privacy")
        authz = child(policy, root, "authz")
        found["policy"] |= keys(policy, root)
        found["policy.privacy"] |= keys(privacy, root)
        found["policy.authz"] |= keys(authz, root)
        found["privacy.masking"] |= keys(child(privacy, root, "masking"), root)
        found["privacy.rowLevelPolicy"] |= keys(child(privacy, root, "rowLevelPolicy"), root)
        found["authz.columnRestrictions"] |= keys(child(authz, root, "columnRestrictions"), root)
        found["authz.rowFilters"] |= keys(child(authz, root, "rowFilters"), root)
    assert {name: set(known) for name, known in protect._POLICY_KEYS_BY_RULE.items()} == found


def test_flx_3414_a_policy_list_past_the_published_bound(sample: Any) -> None:
    from flux_engine.sample.bounds import BOUNDS

    rules = [
        {"principal": f"p{i}", "where": "id > 1"} for i in range(BOUNDS.max_policy_entries + 1)
    ]
    message = _refused(sample, _policy_contract(_TEXT, _filters(*rules)), code="FLX-3414")
    assert "rowFilters" in message and str(BOUNDS.max_policy_entries) in message


def test_flx_3419_a_principal_without_the_protected_view(sample: Any) -> None:
    text = contract(_TEXT)
    assert "principal" in _refused(sample, text, code="FLX-3419", view="as-produced", principal="p")
    assert "principal" in _refused(
        sample, text, code="FLX-3419", view="as-produced", principal="p", rows=3
    )
    document = sample(text, rows=2, principal=None)
    assert document["view"] == "as-produced"


@pytest.mark.parametrize("principal", ["", "  ", 5, ["p"], "a\nb", "a‮b", "a\x00b", "\ud800"])
def test_flx_3419_a_principal_that_is_not_usable_text(sample: Any, principal: Any) -> None:
    assert "principal" in _refused(sample, contract(_TEXT), code="FLX-3419", principal=principal)


def test_flx_3414_a_principal_past_the_name_length_bound(sample: Any) -> None:
    from flux_engine.sample.bounds import BOUNDS

    long = "p" * (BOUNDS.max_name_characters + 1)
    message = _refused(sample, contract(_TEXT), code="FLX-3414", principal=long)
    assert str(BOUNDS.max_name_characters) in message
    sample(contract(_TEXT), view="protected", principal="p" * BOUNDS.max_name_characters, rows=1)


@pytest.mark.parametrize("view", ["", "Protected", "redacted", 5, None, ["protected"]])
def test_flx_3419_a_view_that_is_not_one_of_the_two(sample: Any, view: Any) -> None:
    assert "view" in _refused(sample, contract(_TEXT), code="FLX-3419", view=view)


# ---------------------------------------------------------------------------
# What the view shows
# ---------------------------------------------------------------------------


def _pinning_contract() -> str:
    """Every masking strategy, every restriction kind, a sensitive column, a nested sensitive
    member, and a column that is sensitive and treated."""
    columns: List[Dict[str, Any]] = [
        {"name": "id", "type": "bigint", "required": True},
        {"name": "m_mask", "type": "string"},
        {"name": "m_hash", "type": "varchar(40)"},
        {"name": "m_token", "type": "string", "required": True},
        {"name": "m_encrypt", "type": "string"},
        {"name": "r_last", "type": "string"},
        {"name": "r_first", "type": "string", "required": True},
        {"name": "r_null", "type": "string"},
        {"name": "r_deny", "type": "string"},
        {"name": "r_allow", "type": "string"},
        {"name": "s_phi", "type": "string", "sensitivity": "phi"},
        {
            "name": "s_nested",
            "type": "struct",
            "fields": [
                {"name": "a", "type": "string"},
                {"name": "b", "type": "string", "sensitivity": "pii"},
            ],
        },
        {"name": "s_treated", "type": "string", "sensitivity": "pii"},
        {"name": "plain", "type": "string"},
        {"name": "level_none", "type": "string", "sensitivity": "none"},
        {"name": "level_tokenized", "type": "string", "sensitivity": "tokenized"},
    ]
    policy = {
        "privacy": {
            "masking": [
                {"column": "m_mask", "strategy": "mask", "params": {"keepFirst": 1, "keepLast": 1}},
                {"column": "m_hash", "strategy": "hash", "params": {"saltEnv": "MY_SALT"}},
                {"column": "m_token", "strategy": "tokenize", "params": {"keyEnv": "MY_KEY"}},
                {"column": "m_encrypt", "strategy": "encrypt"},
                {"column": "s_treated", "strategy": "hash"},
            ]
        },
        "authz": {
            "columnRestrictions": [
                {
                    "principal": "group:p",
                    "columns": ["r_last"],
                    "access": "mask",
                    "mask": "last_four",
                },
                {
                    "principal": "group:p",
                    "columns": ["r_first"],
                    "access": "mask",
                    "mask": "first_four",
                },
                {
                    "principal": "group:p",
                    "columns": ["r_null"],
                    "access": "mask",
                    "mask": "nullify",
                },
                {"principal": "group:p", "columns": ["r_deny"], "access": "deny"},
                {"principal": "group:q", "columns": ["r_deny"], "access": "allow"},
                {"principal": "group:q", "columns": ["r_allow"], "access": "allow"},
            ]
        },
    }
    return _policy_contract(columns, policy)


def _by_name(port: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {c["name"]: c for c in port["columns"]}


@pytest.mark.parametrize("principal", [None, "group:p", "group:q", "group:nobody"])
def test_no_changed_column_shows_its_as_produced_value_and_withheld_columns_show_nothing(
    sample: Any, principal: Optional[str]
) -> None:
    text = _pinning_contract()
    base = sample(text, rows=200, seed="pin")
    shown = sample(text, rows=200, seed="pin", view="protected", principal=principal)
    columns = _by_name(shown["ports"][0])
    changed = {name for name, c in columns.items() if c["changed"]}
    withheld = {name for name in changed if columns[name]["change"]["as"] == "withheld"}
    assert changed, "the contract must change something for every principal"
    base_rows, view_rows = rows_of(base), rows_of(shown)
    assert len(base_rows) == len(view_rows) == 200
    compared = 0
    for before, after in zip(base_rows, view_rows, strict=True):
        assert set(after) == set(before) - withheld
        for name in changed - withheld:
            if before[name] is not None:
                compared += 1
                if name == "m_mask":
                    # A mask shows its source's ends, so "never equal" is not its claim (an empty
                    # or all-* source comes back as it was): the claim is the exact one.
                    assert after[name] == mask_text(before[name], 1, 1), name
                else:
                    assert after[name] != before[name], name
        for name in set(before) - changed:
            assert after[name] == before[name], name
    assert compared > 0
    for name in withheld:
        assert not any(name in row for row in view_rows)
        assert columns[name]["change"]["by"] in {"restriction", "sensitivity"}
    assert not any(c["changed"] for c in _by_name(base["ports"][0]).values())
    assert not any("change" in c for c in _by_name(base["ports"][0]).values())


def test_every_strategy_and_restriction_kind_is_reported_with_its_rule(sample: Any) -> None:
    text = _pinning_contract()
    shown = sample(text, rows=20, seed="pin", view="protected", principal="group:p")
    changes = {name: c["change"] for name, c in _by_name(shown["ports"][0]).items() if c["changed"]}
    assert changes == {
        "m_mask": {"by": "masking", "as": "mask"},
        "m_hash": {"by": "masking", "as": "hash"},
        "m_token": {"by": "masking", "as": "tokenize"},
        "m_encrypt": {"by": "masking", "as": "encrypt"},
        "r_last": {"by": "restriction", "as": "last_four"},
        "r_first": {"by": "restriction", "as": "first_four"},
        "r_null": {"by": "restriction", "as": "nullify"},
        "r_deny": {"by": "restriction", "as": "withheld"},
        "r_allow": {"by": "restriction", "as": "withheld"},
        "s_phi": {"by": "sensitivity", "as": "withheld"},
        "s_nested": {"by": "sensitivity", "as": "withheld"},
        "s_treated": {"by": "masking", "as": "hash"},
    }
    nested = _by_name(shown["ports"][0])["s_nested"]
    assert all(m["changed"] is False for m in nested["fields"])


def test_a_withheld_column_is_listed_in_columns_and_absent_from_every_row(sample: Any) -> None:
    shown = sample(_pinning_contract(), rows=30, seed="pin", view="protected")
    port = shown["ports"][0]
    names = [c["name"] for c in port["columns"]]
    assert names[:2] == ["id", "m_mask"] and "s_phi" in names and "r_deny" in names
    for row in port["rows"]:
        assert "s_phi" not in row and "r_deny" not in row and "s_nested" not in row


def test_the_hash_token_and_encrypt_values_have_the_shapes_the_contract_strategies_make(
    sample: Any,
) -> None:
    shown = sample(_pinning_contract(), rows=50, seed="pin", view="protected", principal="group:p")
    for row in rows_of(shown):
        if row["m_hash"] is not None:
            assert re.fullmatch(r"[0-9a-f]{64}", row["m_hash"])
        assert re.fullmatch(r"[0-9a-f]{32}", row["m_token"])
        if row["m_encrypt"] is not None:
            assert row["m_encrypt"].startswith("aesgcm:v1:")
            raw = base64.urlsafe_b64decode(row["m_encrypt"][len("aesgcm:v1:") :])
            assert len(raw) >= 12 + 16
        if row["s_treated"] is not None:
            assert re.fullmatch(r"[0-9a-f]{64}", row["s_treated"])


def test_the_encrypt_stand_in_is_as_long_as_its_value_plus_a_nonce_and_a_tag(sample: Any) -> None:
    columns = [{"name": "t", "type": "string", "required": True}]
    text = _policy_contract(columns, _masking({"column": "t", "strategy": "encrypt"}))
    base = rows_of(sample(text, rows=20))
    shown = rows_of(sample(text, rows=20, view="protected"))
    for before, after in zip(base, shown, strict=True):
        raw = base64.urlsafe_b64decode(after["t"][len("aesgcm:v1:") :])
        assert len(raw) == 12 + len(before["t"].encode("utf-8")) + 16


def test_the_mask_keeps_the_declared_ends_and_the_length(sample: Any) -> None:
    columns = [{"name": "t", "type": "string", "required": True}]
    for first, last in ((0, 4), (1, 1), (2, 0), (0, 0), (30, 30)):
        text = _policy_contract(
            columns,
            _masking(
                {
                    "column": "t",
                    "strategy": "mask",
                    "params": {"keepFirst": first, "keepLast": last},
                }
            ),
        )
        base = rows_of(sample(text, rows=10))
        shown = rows_of(sample(text, rows=10, view="protected"))
        for before, after in zip(base, shown, strict=True):
            value, masked = before["t"], after["t"]
            assert len(masked) == len(value)
            if len(value) <= first + last:
                assert masked == "*" * len(value)
            else:
                assert masked[:first] == value[:first]
                assert masked[len(value) - last :] == value[len(value) - last :]
                assert set(masked[first : len(value) - last]) == {"*"}


def test_the_mask_defaults_keep_the_last_four_characters(sample: Any) -> None:
    text = _policy_contract(_TEXT, _masking({"column": "t", "strategy": "mask"}))
    for before, after in zip(
        rows_of(sample(text, rows=10)),
        rows_of(sample(text, rows=10, view="protected")),
        strict=True,
    ):
        if before["t"] is not None:
            assert after["t"].endswith(before["t"][-4:])
            assert set(after["t"][:-4]) == {"*"}


def test_a_four_character_mask_hashes_a_value_of_four_characters_or_fewer(sample: Any) -> None:
    columns = [
        {"name": "short", "type": "enum('abcd', 'xy', 'longer value')", "required": True},
    ]
    rules = [
        {"principal": "p", "columns": ["short"], "access": "mask", "mask": "last_four"},
    ]
    last = rows_of(
        sample(
            _policy_contract(columns, _restrictions(*rules)),
            rows=60,
            view="protected",
            principal="p",
        )
    )
    rules[0]["mask"] = "first_four"
    first = rows_of(
        sample(
            _policy_contract(columns, _restrictions(*rules)),
            rows=60,
            view="protected",
            principal="p",
        )
    )
    base = rows_of(sample(_policy_contract(columns, _restrictions(*rules)), rows=60))
    kinds = set()
    for before, one, two in zip(base, last, first, strict=True):
        value = before["short"]
        if len(value) <= 4:
            assert re.fullmatch(r"[0-9a-f]{64}", one["short"])
            assert one["short"] == two["short"]
            kinds.add("hashed")
        else:
            assert one["short"] == "XXXXX" + value[-4:] and two["short"] == value[:4] + "XXXXX"
            kinds.add("kept")
    assert kinds == {"hashed", "kept"}


def test_a_restriction_mask_applies_after_a_masking_rule(sample: Any) -> None:
    columns = [{"name": "t", "type": "string", "required": True}]
    policy = {
        **_masking({"column": "t", "strategy": "mask", "params": {"keepFirst": 2, "keepLast": 2}}),
        **_restrictions(
            {"principal": "p", "columns": ["t"], "access": "mask", "mask": "last_four"}
        ),
    }
    text = _policy_contract(columns, policy)
    base = rows_of(sample(text, rows=10))
    document = sample(text, rows=10, view="protected", principal="p")
    assert _by_name(document["ports"][0])["t"]["change"] == {"by": "restriction", "as": "last_four"}
    for before, after in zip(base, rows_of(document), strict=True):
        value = before["t"]
        inner = value[:2] + "*" * (len(value) - 4) + value[-2:]
        assert after["t"] == "XXXXX" + inner[-4:]


def test_null_stays_null(sample: Any) -> None:
    columns = [{"name": "t", "type": "string"}]
    for rule in (
        _masking({"column": "t", "strategy": "hash"}),
        _masking({"column": "t", "strategy": "tokenize"}),
        _masking({"column": "t", "strategy": "encrypt"}),
        _masking({"column": "t", "strategy": "mask"}),
        _restrictions({"principal": "p", "columns": ["t"], "access": "mask", "mask": "last_four"}),
    ):
        text = _policy_contract(columns, rule)
        base = rows_of(sample(text, rows=200))
        shown = rows_of(sample(text, rows=200, view="protected", principal="p"))
        assert any(row["t"] is None for row in base)
        for before, after in zip(base, shown, strict=True):
            assert (before["t"] is None) == (after["t"] is None)


# ---------------------------------------------------------------------------
# Principals
# ---------------------------------------------------------------------------


def _principal_contract() -> str:
    columns = [{"name": "id", "type": "bigint", "required": True}] + [
        {"name": name, "type": "string", "required": True}
        for name in ("open", "ruled", "gated", "banned", "dual")
    ]
    rules = [
        {"principal": "group:allowed", "columns": ["gated"], "access": "allow"},
        {"principal": "group:denied", "columns": ["banned", "gated"], "access": "deny"},
        {"principal": "group:masked", "columns": ["ruled"], "access": "mask", "mask": "last_four"},
        {"principal": "group:masked", "columns": ["gated"], "access": "mask", "mask": "nullify"},
        # A deny beats a mask, and a mask beats an allow, for the principal both name.
        {"principal": "group:both", "columns": ["dual"], "access": "allow"},
        {"principal": "group:both", "columns": ["dual"], "access": "mask", "mask": "first_four"},
        {"principal": "group:deny-mask", "columns": ["dual"], "access": "mask", "mask": "nullify"},
        {"principal": "group:deny-mask", "columns": ["dual"], "access": "deny"},
        {"principal": "group:other", "columns": ["dual"], "access": "deny"},
        {"principal": "group:other", "columns": ["ruled"], "access": "deny"},
    ]
    return _policy_contract(columns, _restrictions(*rules))


def _shown_columns(sample: Any, principal: Optional[str]) -> Dict[str, Optional[str]]:
    """Each column of the principal's view: how it was changed, or None when shown as made."""
    document = sample(_principal_contract(), rows=30, view="protected", principal=principal)
    out: Dict[str, Optional[str]] = {}
    for name, column in _by_name(document["ports"][0]).items():
        out[name] = column["change"]["as"] if column["changed"] else None
    rows = rows_of(document)
    for name, how in out.items():
        assert (how == "withheld") == (not any(name in r for r in rows)), name
    return out


def test_a_principal_that_is_allowed_denied_masked_unnamed_or_absent(sample: Any) -> None:
    assert _shown_columns(sample, "group:allowed") == {
        "id": None,
        "open": None,
        "ruled": None,
        "gated": None,
        "banned": None,
        "dual": "withheld",
    }
    assert _shown_columns(sample, "group:denied") == {
        "id": None,
        "open": None,
        "ruled": None,
        "gated": "withheld",
        "banned": "withheld",
        "dual": "withheld",
    }
    assert _shown_columns(sample, "group:masked") == {
        "id": None,
        "open": None,
        "ruled": "last_four",
        "gated": "nullify",
        "banned": None,
        "dual": "withheld",
    }
    # Nothing names group:unnamed, so it reads a column unless an allow names it: gated and
    # dual are readable only by the principals their allows name. A denial of another
    # principal (banned) or a mask for another principal (ruled) does not reach it.
    assert _shown_columns(sample, "group:unnamed") == {
        "id": None,
        "open": None,
        "ruled": None,
        "gated": "withheld",
        "banned": None,
        "dual": "withheld",
    }
    # No principal: every column any restriction names is withheld.
    assert _shown_columns(sample, None) == {
        "id": None,
        "open": None,
        "ruled": "withheld",
        "gated": "withheld",
        "banned": "withheld",
        "dual": "withheld",
    }


def test_a_mask_beats_an_allow_and_a_deny_beats_a_mask_for_one_principal(sample: Any) -> None:
    assert _shown_columns(sample, "group:both")["dual"] == "first_four"
    assert _shown_columns(sample, "group:deny-mask")["dual"] == "withheld"


def test_a_column_only_a_deny_for_another_principal_names_is_shown_to_the_rest(
    sample: Any,
) -> None:
    columns = [{"name": "id", "type": "bigint"}, {"name": "t", "type": "string"}]
    text = _policy_contract(
        columns, _restrictions({"principal": "a", "columns": ["t"], "access": "deny"})
    )
    assert (
        _by_name(sample(text, view="protected", principal="b", rows=3)["ports"][0])["t"]["changed"]
        is False
    )
    assert (
        _by_name(sample(text, view="protected", principal="a", rows=3)["ports"][0])["t"]["changed"]
        is True
    )


def test_a_principal_is_matched_as_normalised_text(sample: Any) -> None:
    columns = [{"name": "t", "type": "string"}]
    text = _policy_contract(
        columns, _restrictions({"principal": "café", "columns": ["t"], "access": "allow"})
    )
    decomposed = "café"
    document = sample(text, view="protected", principal=decomposed, rows=3)
    assert _by_name(document["ports"][0])["t"]["changed"] is False


def test_the_principal_and_the_options_are_recorded(sample: Any) -> None:
    text = _principal_contract()
    shown = sample(text, rows=3, view="protected", principal="group:masked")
    assert shown["view"] == "protected" and shown["principal"] == "group:masked"
    options = shown["reproducibility"]["options"]
    assert options["view"] == "protected" and options["principal"] == "group:masked"
    none = sample(text, rows=3, view="protected")
    assert none["principal"] is None and none["reproducibility"]["options"]["principal"] is None
    base = sample(text, rows=3)
    assert base["view"] == "as-produced" and "principal" not in base and "protection" not in base
    assert base["reproducibility"]["options"]["view"] == "as-produced"
    assert base["reproducibility"]["options"]["principal"] is None


def test_the_protected_result_says_its_values_are_illustrative(sample: Any) -> None:
    shown = sample(_principal_contract(), rows=3, view="protected")
    assert shown["protection"] == {
        "illustrative": True,
        "note": (
            "hash, token and encrypt values use keys derived from the seed, not the contract's "
            "saltEnv or keyEnv"
        ),
    }


# ---------------------------------------------------------------------------
# Row filters
# ---------------------------------------------------------------------------


_ROW_COLUMNS: List[Dict[str, Any]] = [
    {"name": "id", "type": "bigint", "required": True},
    {"name": "tier", "type": "enum('gold', 'silver', 'bronze')", "required": True},
    {"name": "amount", "type": "decimal(8,2)"},
    {"name": "ratio", "type": "double"},
    {"name": "active", "type": "boolean"},
    {"name": "joined", "type": "date", "required": True},
    {"name": "seen", "type": "timestamp_ltz(3)", "required": True},
    {"name": "gone", "type": "timestamp_ltz(3)", "required": True},
    {"name": "ref", "type": "uuid", "required": True},
    {"name": "note", "type": "string"},
]


def _row_contract(policy: Dict[str, Any], version: str = "0.7.7") -> str:
    return _policy_contract(_ROW_COLUMNS, policy, version=version)


def _kept(base: List[Dict[str, Any]], tests: List[Callable[[Dict[str, Any]], bool]]) -> List[Any]:
    return [r["id"] for r in base if all(t(r) for t in tests)]


def _gold(row: Dict[str, Any]) -> bool:
    return row["tier"] == "gold" and row["amount"] is not None


def _big(row: Dict[str, Any]) -> bool:
    return row["amount"] is not None and Decimal(row["amount"]) > Decimal("5000.50")


def _recent(row: Dict[str, Any]) -> bool:
    return date.fromisoformat(row["joined"]) >= date.fromisoformat("2025-09-01")


def _active(row: Dict[str, Any]) -> bool:
    return row["active"] is True


_FILTERS = [
    {
        "principal": "group:gold",
        "where": "tier = 'gold' AND amount IS NOT NULL",
        "name": "gold_rows",
    },
    {"principal": "group:big", "where": "amount > 5000.50"},
    {"principal": "group:dates", "where": "joined >= DATE '2025-09-01' AND active"},
]


def test_row_filters_with_no_principal_keep_only_rows_every_filter_selects(sample: Any) -> None:
    text = _row_contract(_filters(*_FILTERS))
    base = rows_of(sample(text, rows=400, seed="f"))
    shown = sample(text, rows=400, seed="f", view="protected")
    port = shown["ports"][0]
    expected = _kept(base, [_gold, _big, _recent, _active])
    assert [r["id"] for r in port["rows"]] == expected and 0 < len(expected) < 400
    assert port["rowCount"] == len(expected)
    assert port["protection"] == {
        "rowFilters": ["rowFilters[0]:gold_rows", "rowFilters[1]", "rowFilters[2]"],
        "rowLevelPolicy": False,
    }


@pytest.mark.parametrize(
    ("principal", "tests", "applied"),
    [
        ("group:gold", [_gold], ["rowFilters[0]:gold_rows"]),
        ("group:big", [_big], ["rowFilters[1]"]),
        ("group:dates", [_recent, _active], ["rowFilters[2]"]),
        ("group:unnamed", [], []),
    ],
)
def test_row_filters_with_a_principal_apply_only_that_principals_filter(
    sample: Any, principal: str, tests: List[Callable[[Dict[str, Any]], bool]], applied: List[str]
) -> None:
    text = _row_contract(_filters(*_FILTERS))
    base = rows_of(sample(text, rows=400, seed="f"))
    port = sample(text, rows=400, seed="f", view="protected", principal=principal)["ports"][0]
    assert [r["id"] for r in port["rows"]] == _kept(base, tests)
    assert port["protection"]["rowFilters"] == applied


def test_the_row_level_policy_applies_to_every_reader_before_the_row_filters(sample: Any) -> None:
    policy = {
        **_filters(*_FILTERS),
        "privacy": {"rowLevelPolicy": {"expression": "active = TRUE AND ratio > 0"}},
    }
    text = _row_contract(policy)
    base = rows_of(sample(text, rows=400, seed="f"))

    def open_row(row: Dict[str, Any]) -> bool:
        return row["active"] is True and row["ratio"] is not None and Decimal(row["ratio"]) > 0

    for principal, tests in ((None, [_gold, _big, _recent]), ("group:gold", [_gold]), ("x", [])):
        port = sample(text, rows=400, seed="f", view="protected", principal=principal)["ports"][0]
        assert [r["id"] for r in port["rows"]] == _kept(base, [open_row] + tests)
        assert port["protection"]["rowLevelPolicy"] is True


def test_predicates_read_every_scalar_kind_as_the_expression_language_does(sample: Any) -> None:
    policy = {
        "privacy": {
            "rowLevelPolicy": {
                "expression": "seen >= gone AND ref <> '' AND note IS NOT NULL AND amount <= 9999.99"
            }
        }
    }
    text = _row_contract(policy)
    base = rows_of(sample(text, rows=300, seed="k"))

    def holds(row: Dict[str, Any]) -> bool:
        return (
            row["seen"] >= row["gone"]
            and row["note"] is not None
            and row["amount"] is not None
            and Decimal(row["amount"]) <= Decimal("9999.99")
        )

    port = sample(text, rows=300, seed="k", view="protected")["ports"][0]
    assert [r["id"] for r in port["rows"]] == _kept(base, [holds])
    assert 0 < port["rowCount"] < 300


def test_a_row_the_predicate_does_not_select_as_true_is_dropped_so_a_port_may_show_none(
    sample: Any,
) -> None:
    text = _row_contract({"privacy": {"rowLevelPolicy": {"expression": "id < 0"}}})
    document = sample(text, rows=20, view="protected")
    port = document["ports"][0]
    assert port["rowCount"] == 0 and port["rows"] == []
    assert port["digest"].startswith("sha256:") and document["parameters"]["rows"] == 20


def test_the_predicates_read_the_rows_before_any_column_is_treated(sample: Any) -> None:
    columns = [{"name": "id", "type": "bigint", "required": True}, {"name": "t", "type": "string"}]
    policy = {
        "privacy": {"masking": [{"column": "t", "strategy": "hash"}]},
        "authz": {
            "columnRestrictions": [{"principal": "p", "columns": ["t"], "access": "deny"}],
            "rowFilters": [{"principal": "p", "where": "t IS NOT NULL"}],
        },
    }
    text = _policy_contract(columns, policy)
    base = rows_of(sample(text, rows=100))
    document = sample(text, rows=100, view="protected", principal="p")
    port = document["ports"][0]
    assert [r["id"] for r in port["rows"]] == [r["id"] for r in base if r["t"] is not None]
    assert all("t" not in r for r in port["rows"])


def test_a_declared_rule_is_applied_whichever_fluid_version_the_contract_names(
    sample: Any,
) -> None:
    for version in ("0.7.3", "0.7.4", "0.7.5", "0.7.6", "0.7.7"):
        policy = {
            **_masking({"column": "note", "strategy": "hash"}),
            **_filters({"principal": "p", "where": "tier = 'gold'"}),
        }
        text = _row_contract(policy, version=version)
        shown = sample(text, rows=60, seed="v", view="protected", principal="p")["ports"][0]
        assert shown["rows"] and all(r["tier"] == "gold" for r in shown["rows"]), version
        assert _by_name(shown)["note"]["change"] == {"by": "masking", "as": "hash"}, version


# ---------------------------------------------------------------------------
# Streams
# ---------------------------------------------------------------------------


def _stream_text(
    value_sensitivity: Optional[Dict[str, str]] = None,
    key_sensitivity: Optional[Dict[str, str]] = None,
) -> str:
    document = yaml.safe_load((FIXTURES / "streams.fluid.yaml").read_text(encoding="utf-8"))
    stream = document["builds"][0]["properties"]["stream"]
    for column in stream["schema"]:
        if column["name"] in (value_sensitivity or {}):
            column["sensitivity"] = (value_sensitivity or {})[column["name"]]
    for column in stream["key"]["schema"]:
        if column["name"] in (key_sensitivity or {}):
            column["sensitivity"] = (key_sensitivity or {})[column["name"]]
    return json.dumps(document)


def test_an_input_stream_withholds_a_sensitive_column_and_a_sensitive_key(sample: Any) -> None:
    text = _stream_text({"bed_id": "pii", "read_at": "restricted"}, {"bed_id": "phi"})
    base = sample(text, rows=40, seed="s", port="ingest-readings/stream")
    shown = sample(text, rows=40, seed="s", port="ingest-readings/stream", view="protected")
    port = shown["ports"][0]
    assert port["rowCount"] == 40 and port["protection"] == {
        "rowFilters": [],
        "rowLevelPolicy": False,
    }
    values = _by_name(port)
    assert values["bed_id"]["change"] == {"by": "sensitivity", "as": "withheld"}
    assert values["read_at"]["change"] == {"by": "sensitivity", "as": "withheld"}
    assert values["moisture"]["changed"] is False
    assert port["keyColumns"][0]["change"] == {"by": "sensitivity", "as": "withheld"}
    for before, after in zip(rows_of(base), rows_of(shown), strict=True):
        assert set(after["value"]) == set(before["value"]) - {"bed_id", "read_at"}
        assert after["value"]["moisture"] == before["value"]["moisture"]
        assert after["key"] is None
    # The records are laid out from what remains: with the event-time column withheld, the
    # timestamps count back from the as-of day and no record's partition comes from the key.
    assert [r["timestamp"] for r in rows_of(shown)][0] == "2026-01-30T23:59:20.000Z"
    assert port["digest"] != base["ports"][0]["digest"]


def test_an_input_stream_is_unchanged_when_nothing_in_it_is_sensitive(sample: Any) -> None:
    text = _stream_text({"moisture": "internal"}, {"bed_id": "none"})
    base = sample(text, rows=30, seed="s")
    shown = sample(text, rows=30, seed="s", view="protected")
    assert [p["rows" if "rows" in p else "records"] for p in shown["ports"]] == [
        p["rows" if "rows" in p else "records"] for p in base["ports"]
    ]
    assert [p["digest"] for p in shown["ports"]] == [p["digest"] for p in base["ports"]]


# ---------------------------------------------------------------------------
# Determinism, the as-produced view, and what the stand-ins never read
# ---------------------------------------------------------------------------


def test_the_protected_view_is_identical_across_runs(sample: Any) -> None:
    text = _pinning_contract()
    first = sample(text, rows=120, seed="d", view="protected", principal="group:p")
    second = sample(text, rows=120, seed="d", view="protected", principal="group:p")
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    other = sample(text, rows=120, seed="e", view="protected", principal="group:p")
    assert rows_of(other) != rows_of(first)


def test_the_as_produced_view_is_what_it_was_and_the_view_keyword_changes_nothing_in_it(
    sample: Any,
) -> None:
    text = _pinning_contract()
    default = sample(text, rows=100, seed="a")
    explicit = sample(text, rows=100, seed="a", view="as-produced")
    assert json.dumps(default, sort_keys=True) == json.dumps(explicit, sort_keys=True)
    assert default["view"] == "as-produced"
    for port in default["ports"]:
        assert port["rowCount"] == 100 and "protection" not in port
        assert all(c["changed"] is False and "change" not in c for c in port["columns"])


def test_the_protected_view_draws_nothing_from_the_seed_streams(sample: Any) -> None:
    text = _pinning_contract()
    base = rows_of(sample(text, rows=80, seed="n"))
    shown = rows_of(sample(text, rows=80, seed="n", view="protected", principal="group:p"))
    for before, after in zip(base, shown, strict=True):
        for name in ("id", "plain", "level_none", "level_tokenized"):
            assert after[name] == before[name]


def test_the_stand_in_keys_come_from_the_seed_and_never_from_the_environment(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _pinning_contract()
    without = sample(text, rows=40, seed="k", view="protected", principal="group:p")
    for name in ("MY_SALT", "MY_KEY", "FLUID_PII_HASH_SECRET", "FLUID_PII_TOKENIZATION_KEY"):
        monkeypatch.setenv(name, "an-environment-secret-0123456789abcdef")
    monkeypatch.setenv(
        "FLUID_PII_ENCRYPTION_SECRET_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    )
    with_env = sample(text, rows=40, seed="k", view="protected", principal="group:p")
    assert json.dumps(without, sort_keys=True) == json.dumps(with_env, sort_keys=True)
    assert "an-environment-secret" not in json.dumps(with_env)
    other = sample(text, rows=40, seed="m", view="protected", principal="group:p")
    assert [r["m_hash"] for r in rows_of(other)] != [r["m_hash"] for r in rows_of(without)]


def test_the_stand_in_salt_is_not_a_stream_of_the_sample_seed_tree() -> None:
    from flux_engine.sample.protect import StandIns

    assert StandIns(1).hash("v") == StandIns(1).hash("v")
    assert StandIns(1).hash("v") != StandIns(2).hash("v")
    assert StandIns(1).token("v") != StandIns(1).hash("v")[:32]
    assert StandIns(1).encrypt("v", "a") != StandIns(1).encrypt("v", "b")


# ---------------------------------------------------------------------------
# The result document and the byte budget
# ---------------------------------------------------------------------------


def _validate(document: Any) -> None:
    from jsonschema import Draft202012Validator

    from flux_engine.result_format import result_schema

    Draft202012Validator(result_schema("sample")).validate(document)


@pytest.mark.parametrize("principal", [None, "group:p"])
def test_a_protected_result_matches_its_schema_through_the_command_and_the_facade(
    principal: Optional[str], capsys: pytest.CaptureFixture[str], tmp_path: Any
) -> None:
    import asyncio

    from flux_engine import engine
    from flux_engine.cli import main

    path = tmp_path / "c.fluid.yaml"
    text = _pinning_contract()
    path.write_text(text, encoding="utf-8")
    argv = ["sample", str(path), "--rows", "25", "--as-of", AS_OF, "--view", "protected", "--json"]
    if principal:
        argv += ["--principal", principal]
    assert main(argv) == 0
    out = capsys.readouterr().out
    document = json.loads(out)
    _validate(document)
    result = asyncio.run(
        engine.sample(text, rows=25, as_of=AS_OF, view="protected", principal=principal)
    )
    assert out == json.dumps(engine.envelope(result), indent=2, sort_keys=True) + "\n"
    assert document["artifacts"]["view"] == "protected"
    assert document["artifacts"]["principal"] == principal


def test_a_filtered_port_with_no_rows_matches_its_schema(sample: Any) -> None:
    text = _row_contract({"privacy": {"rowLevelPolicy": {"expression": "id < 0"}}})
    shown = sample(text, rows=5, view="protected")
    _validate(
        {
            "formatVersion": "1.2",
            "stage": "sample",
            "exitCode": 0,
            "ok": True,
            "artifacts": shown,
            "error": None,
        }
    )


def test_the_command_refuses_a_principal_without_the_protected_view(
    capsys: pytest.CaptureFixture[str], tmp_path: Any
) -> None:
    from flux_engine.cli import main

    path = tmp_path / "c.fluid.yaml"
    path.write_text(contract(_TEXT), encoding="utf-8")
    assert main(["sample", str(path), "--principal", "p", "--json"]) == 1
    document = json.loads(capsys.readouterr().out)
    assert document["error"]["code"] == "FLX-3419" and "principal" in document["error"]["message"]
    assert main(["sample", str(path), "--view", "nonsense", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "FLX-3419"


def test_self_describe_names_both_views_and_the_new_bounds() -> None:
    from flux_engine.describe import self_describe

    mode = self_describe()["sample"]
    assert mode["views"] == ["as-produced", "protected"]
    assert (
        mode["bounds"]["maxKeepCharacters"] == 64
        and mode["bounds"]["maxPolicyEntries"] == 1000
        and (
            mode["bounds"]["maxPredicateText"],
            mode["bounds"]["maxPredicateWork"],
        )
        == (200_000, 10_000_000)
    )


def test_the_byte_bound_counts_what_treatment_adds(sample: Any) -> None:
    """A hashed one-character text is longer than its source: the estimate must say so."""
    columns = [{"name": f"c{i}", "type": "varchar(1)", "required": True} for i in range(1000)]
    masking = _masking(*({"column": f"c{i}", "strategy": "hash"} for i in range(1000)))
    plain = contract(columns)
    treated = _policy_contract(columns, masking)
    assert sample(plain, rows=1000, view="protected")["ports"][0]["rowCount"] == 1000
    message = _refused(sample, treated, code="FLX-3414", rows=1000)
    assert "bytes as JSON" in message
    # The same contract is not refused as produced: only the hashes make the rows too long.
    assert sample(treated, rows=1000)["ports"][0]["rowCount"] == 1000


# ---------------------------------------------------------------------------
# Properties
# ---------------------------------------------------------------------------

_LEVELS = st.text(alphabet="abcdefXYZ 0123456789-_.", min_size=1, max_size=12)


@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(
    levels=st.lists(_LEVELS, min_size=1, max_size=5, unique=True),
    strategy=st.sampled_from(["mask", "hash", "tokenize", "encrypt"]),
    keep_first=st.integers(0, 64),
    keep_last=st.integers(0, 64),
    seed=st.text(alphabet="abcdef0123", min_size=1, max_size=6),
)
def test_no_masked_value_equals_its_source(
    sample: Any, levels: List[str], strategy: str, keep_first: int, keep_last: int, seed: str
) -> None:
    quoted = ", ".join("'" + level + "'" for level in levels)
    columns = [{"name": "t", "type": f"enum({quoted})", "required": True}]
    rule = {"column": "t", "strategy": strategy, "params": {}}
    if strategy == "mask":
        rule["params"] = {"keepFirst": keep_first, "keepLast": keep_last}
    text = _policy_contract(columns, _masking(rule))
    base = rows_of(sample(text, rows=12, seed=seed))
    shown = rows_of(sample(text, rows=12, seed=seed, view="protected"))
    for before, after in zip(base, shown, strict=True):
        if strategy == "mask":
            _assert_masked(before["t"], after["t"], keep_first, keep_last)
        else:
            assert after["t"] != before["t"]


def _assert_masked(value: str, masked: str, keep_first: int, keep_last: int) -> None:
    """The exact claim of a mask: its length is kept, every character outside the kept ends is
    `*`, and a value no longer than the kept ends is all `*`. (A source that is empty or already
    all `*` comes back as it was, and nothing is revealed.)"""
    assert len(masked) == len(value)
    if len(value) <= keep_first + keep_last:
        assert masked == "*" * len(value)
    else:
        assert masked[:keep_first] == value[:keep_first]
        assert masked[len(value) - keep_last :] == value[len(value) - keep_last :]
        assert set(masked[keep_first : len(value) - keep_last]) == {"*"}


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(
    pattern=st.sampled_from(["^$", "^[*]{1,6}$", "^[*]{0,3}x?$", "^a[*]{2}b$"]),
    keep_first=st.integers(0, 8),
    keep_last=st.integers(0, 8),
)
def test_a_mask_of_an_empty_or_all_star_source_keeps_the_exact_claim(
    sample: Any, pattern: str, keep_first: int, keep_last: int
) -> None:
    columns = [
        {
            "name": "t",
            "type": "string",
            "required": True,
            "validationRules": [{"type": "regex", "constraint": pattern}],
        }
    ]
    rule = {
        "column": "t",
        "strategy": "mask",
        "params": {"keepFirst": keep_first, "keepLast": keep_last},
    }
    text = _policy_contract(columns, _masking(rule))
    base = rows_of(sample(text, rows=12))
    shown = rows_of(sample(text, rows=12, view="protected"))
    for before, after in zip(base, shown, strict=True):
        _assert_masked(before["t"], after["t"], keep_first, keep_last)


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(
    levels=st.lists(_LEVELS, min_size=1, max_size=5, unique=True),
    mask=st.sampled_from(["last_four", "first_four", "nullify"]),
)
def test_a_restriction_mask_makes_exactly_the_value_its_kind_says(
    sample: Any, levels: List[str], mask: str
) -> None:
    quoted = ", ".join("'" + level + "'" for level in levels)
    columns = [{"name": "t", "type": f"enum({quoted})", "required": True}]
    rule = {"principal": "p", "columns": ["t"], "access": "mask", "mask": mask}
    text = _policy_contract(columns, _restrictions(rule))
    base = rows_of(sample(text, rows=12))
    shown = rows_of(sample(text, rows=12, view="protected", principal="p"))
    for before, after in zip(base, shown, strict=True):
        value = before["t"]
        if mask == "nullify":
            assert after["t"] is None
        elif len(value) <= 4:
            assert re.fullmatch(r"[0-9a-f]{64}", after["t"])
        elif mask == "last_four":
            assert after["t"] == "XXXXX" + value[-4:]
        else:
            assert after["t"] == value[:4] + "XXXXX"


def test_an_encrypt_value_cannot_be_read_back_with_the_key_the_seed_gives() -> None:
    import hmac

    from flux_engine.sample.protect import StandIns

    stand_ins = StandIns(7)
    key = stand_ins._encrypt_key
    for value in ("garden-gate-0042", "a", "library card 9", "x" * 70):
        text = stand_ins.encrypt(value, "member")
        payload = base64.urlsafe_b64decode(text[len("aesgcm:v1:") :])
        plain = value.encode("utf-8")
        nonce, body = payload[:12], payload[12:-16]
        assert len(body) == len(plain)
        stream = b"".join(
            hmac.new(key, label + nonce + n.to_bytes(4, "big"), "sha256").digest()
            for label in (b"stream\x00", b"body\x00")
            for n in range((len(plain) + 31) // 32)
        )
        for start in range(0, len(stream) - len(plain) + 1):
            window = stream[start : start + len(plain)]
            assert bytes(a ^ b for a, b in zip(body, window, strict=True)) != plain


# ---------------------------------------------------------------------------
# Fix round 1
# ---------------------------------------------------------------------------


def _and_tree(terms: List[str]) -> str:
    if len(terms) == 1:
        return terms[0]
    half = len(terms) // 2
    return "(" + _and_tree(terms[:half]) + " AND " + _and_tree(terms[half:]) + ")"


#: About 3.5 KB of predicate text: a balanced tree of 256 comparisons.
_BIG = _and_tree(["id >= 0"] * 256)


def _count_parses(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    from flux_engine import expr2

    seen: List[str] = []
    real = expr2.parse

    def counting(text: str, **options: Any) -> Any:
        seen.append(text)
        return real(text, **options)

    monkeypatch.setattr(expr2, "parse", counting)
    return seen


def test_a_predicate_text_is_parsed_and_checked_once_per_port(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = [{"principal": f"p{i}", "where": _BIG} for i in range(100)]
    policy = {**_filters(*rules), "privacy": {"rowLevelPolicy": {"expression": _BIG}}}
    seen = _count_parses(monkeypatch)
    document = sample(_policy_contract(_TEXT, policy), rows=5, view="protected", principal="p1")
    assert seen == [_BIG]
    assert document["ports"][0]["rowCount"] == 5


def test_the_predicate_text_of_a_policy_is_bounded_before_any_of_it_is_parsed(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flux_engine.sample.bounds import BOUNDS

    count = BOUNDS.max_predicate_text // len(_BIG) + 2
    rules = [{"principal": f"p{i}", "where": f"id >= {i} AND {_BIG}"} for i in range(count)]
    seen = _count_parses(monkeypatch)
    message = _refused(sample, _policy_contract(_TEXT, _filters(*rules)), code="FLX-3414", rows=1)
    assert "predicate text" in message and str(BOUNDS.max_predicate_text) in message
    assert seen == []


def test_the_predicate_work_of_a_request_is_bounded_before_any_row_is_made(
    sample: Any,
) -> None:
    from flux_engine.sample.bounds import BOUNDS

    count = BOUNDS.max_predicate_text // (len(_BIG) + 12) - 1
    rules = [{"principal": f"p{i}", "where": f"id >= {i} AND {_BIG}"} for i in range(count)]
    text = _policy_contract(_TEXT, _filters(*rules))
    # The deadline only stops a sample that lacks the bound from running on; the planning before the
    # bound takes seconds on a busy shared runner, so it leaves room for that.
    message = _refused(sample, text, code="FLX-3414", rows=10_000, deadline=60)
    assert "predicate work" in message and str(BOUNDS.max_predicate_work) in message
    # The same policy for a few rows is inside the bound.
    assert sample(text, rows=2, view="protected")["ports"][0]["rowCount"] == 2


def test_the_deadline_is_checked_while_the_policy_is_planned(
    sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = [{"principal": f"p{i}", "where": f"id >= {i}"} for i in range(6)]
    policy = {**_filters(*rules), "privacy": {"rowLevelPolicy": {"expression": "id >= -1"}}}
    document = {
        "fluidVersion": "0.7.7",
        "exposes": [
            {"exposeId": f"port{n}", "contract": {"schema": _TEXT}, "policy": policy}
            for n in range(4)
        ],
    }
    ticks = iter(range(10_000))
    seen = _count_parses(monkeypatch)
    message = _refused(
        sample,
        json.dumps(document),
        code="FLX-3417",
        rows=5,
        deadline=3.5,
        clock=lambda: float(next(ticks)),
    )
    assert "deadline" in message
    # Four ports hold 7 texts each; planning stops at the deadline, not after all 28.
    assert len(seen) < 28


def test_two_masking_rules_for_one_column_are_refused(sample: Any) -> None:
    rules = [
        {"column": "t", "strategy": "mask"},
        {"column": "t", "strategy": "hash"},
    ]
    message = _refused(sample, _policy_contract(_TEXT, _masking(*rules)))
    assert "privacy.masking[1]" in message and "privacy.masking[0]" in message


@pytest.mark.parametrize("principal", [" group:a", "group:a ", "\tgroup:a", "group:a "])
def test_a_principal_with_leading_or_trailing_whitespace_is_refused(
    sample: Any, principal: str
) -> None:
    text = _policy_contract(
        _TEXT, _restrictions({"principal": "group:a", "columns": ["t"], "access": "deny"})
    )
    assert "principal" in _refused(sample, text, code="FLX-3419", principal=principal)


@pytest.mark.parametrize("principal", ["GROUP:A", "Group:a", "group:A"])
def test_a_principal_that_differs_from_a_declared_one_only_in_case_is_refused(
    sample: Any, principal: str
) -> None:
    for policy in (
        _restrictions({"principal": "group:a", "columns": ["t"], "access": "deny"}),
        _filters({"principal": "group:a", "where": "id > 1"}),
    ):
        message = _refused(sample, _policy_contract(_TEXT, policy), principal=principal)
        assert "case" in message and "group" not in message


_NULLS = [
    {
        "name": "n",
        "type": "int",
        "validationRules": [{"type": "range", "constraint": "between 0 and 3"}],
    },
    {"name": "id", "type": "bigint", "required": True},
    {"name": "flag", "type": "boolean"},
]


def _kept_by_predicate(sample: Any, expression: str) -> List[Optional[int]]:
    text = _policy_contract(_NULLS, {"privacy": {"rowLevelPolicy": {"expression": expression}}})
    base = rows_of(sample(text, rows=400, seed="nl"))
    assert any(r["n"] is None for r in base) and any(r["n"] is not None for r in base)
    shown = rows_of(sample(text, rows=400, seed="nl", view="protected"))
    kept: List[Optional[int]] = []
    wanted = iter(shown)
    row = next(wanted, None)
    for before in base:  # the view keeps the rows' order, and an id is not always unique
        if row is not None and before == row:
            kept.append(before["n"])
            row = next(wanted, None)
    assert row is None
    return kept


@pytest.mark.parametrize(
    ("expression", "holds"),
    [
        ("NOT (n > 1)", lambda n: not n > 1),
        ("n NOT IN (1, 2)", lambda n: n not in (1, 2)),
        ("(n > 1) = FALSE", lambda n: not n > 1),
        ("n NOT BETWEEN 1 AND 2", lambda n: not 1 <= n <= 2),
        ("n IS DISTINCT FROM 2", lambda n: n != 2),
    ],
)
def test_a_predicate_with_a_negation_drops_a_row_in_which_a_column_it_reads_is_null(
    sample: Any, expression: str, holds: Any
) -> None:
    text = _policy_contract(_NULLS, {"privacy": {"rowLevelPolicy": {"expression": expression}}})
    base = rows_of(sample(text, rows=400, seed="nl"))
    shown = rows_of(sample(text, rows=400, seed="nl", view="protected"))
    expected = [r["id"] for r in base if r["n"] is not None and holds(r["n"])]
    assert [r["id"] for r in shown] == expected and expected
    assert not any(r["n"] is None for r in shown)


def test_a_predicate_over_a_boolean_comparison_drops_a_row_with_a_null_column(
    sample: Any,
) -> None:
    text = _policy_contract(_NULLS, {"privacy": {"rowLevelPolicy": {"expression": "flag = FALSE"}}})
    base = rows_of(sample(text, rows=400, seed="nl"))
    shown = rows_of(sample(text, rows=400, seed="nl", view="protected"))
    assert [r["id"] for r in shown] == [r["id"] for r in base if r["flag"] is False]


def test_is_null_keeps_the_null_row_and_a_predicate_without_negation_is_unchanged(
    sample: Any,
) -> None:
    only_null = _kept_by_predicate(sample, "n IS NULL")
    assert only_null and all(n is None for n in only_null)
    mixed = _kept_by_predicate(sample, "n > 1 OR n IS NULL")
    assert any(n is None for n in mixed) and all(n is None or n > 1 for n in mixed)
    assert all(n is not None for n in _kept_by_predicate(sample, "n IN (1, 2) AND id >= 0"))
    assert any(n is None for n in _kept_by_predicate(sample, "n IS NULL OR id >= 0"))


def test_every_row_filter_is_checked_whichever_principal_is_asked_for(sample: Any) -> None:
    text = _policy_contract(
        _TEXT,
        _filters(
            {"principal": "group:a", "where": "id > 1"},
            {"principal": "group:b", "where": "id >"},
        ),
    )
    message = _refused(sample, text, principal="group:a")
    assert "rowFilters[1]" in message
    _refused(sample, text, principal="group:nobody")


@pytest.mark.parametrize("access", ["allow", "deny"])
def test_a_mask_together_with_allow_or_deny_is_refused(sample: Any, access: str) -> None:
    rule = {"principal": "p", "columns": ["t"], "access": access, "mask": "last_four"}
    assert "mask" in _refused(sample, _policy_contract(_TEXT, _restrictions(rule)))


def test_a_filter_is_reported_by_position_and_by_name_only_when_the_name_is_a_fluid_name(
    sample: Any,
) -> None:
    secret = "group:secret-principal"
    rules = [
        {"principal": secret, "where": "id > 0", "name": "Not A Fluid Name " + "x" * 5_000},
        {"principal": "group:b", "where": "id > 0", "name": "gold_rows"},
        {"principal": "group:c", "where": "id > 0"},
    ]
    document = sample(_policy_contract(_TEXT, _filters(*rules)), rows=3, view="protected")
    protection = document["ports"][0]["protection"]
    assert protection["rowFilters"] == ["rowFilters[0]", "rowFilters[1]:gold_rows", "rowFilters[2]"]
    assert secret not in json.dumps(document) and "Not A Fluid" not in json.dumps(document)
    named = sample(
        _policy_contract(_TEXT, _filters(*rules)), rows=3, view="protected", principal=secret
    )
    assert named["ports"][0]["protection"]["rowFilters"] == ["rowFilters[0]"]


def test_the_text_output_of_the_protected_view_names_the_view_and_what_it_withheld() -> None:
    from flux_engine.stages.sample import sample as stage

    text = _pinning_contract()
    shown = stage(text, rows=3, seed="t", as_of=AS_OF, view="protected", principal="group:p")
    lines = shown.stdout.splitlines()
    assert lines[0] == "# view protected, a principal was given"
    assert lines[1].startswith("# illustrative: hash, token and encrypt values use keys")
    header = lines[2]
    assert header.startswith('# output "shelf": 3 rows, sha256:')
    assert header.endswith('; withheld ["r_deny", "r_allow", "s_phi", "s_nested"]')
    assert "group:p" not in shown.stdout
    none = stage(text, rows=3, seed="t", as_of=AS_OF, view="protected")
    assert none.stdout.splitlines()[0] == "# view protected, no principal"
    plain = stage(text, rows=3, seed="t", as_of=AS_OF)
    assert plain.stdout.startswith('# output "shelf": 3 rows, sha256:')
    assert "view" not in plain.stdout.splitlines()[0] and "withheld" not in plain.stdout


# ---------------------------------------------------------------------------
# Fix round 2
# ---------------------------------------------------------------------------

_G1_COLUMNS: List[Dict[str, Any]] = [
    {"name": "id", "type": "bigint", "required": True},
    {
        "name": "n",
        "type": "bigint",
        "validationRules": [{"type": "range", "constraint": "between 0 and 3"}],
    },
    {"name": "d", "type": "date"},
    {"name": "b", "type": "boolean"},
    {"name": "region", "type": "enum('EU', 'US')", "required": True},
    {"name": "tier", "type": "string", "required": True},
]


def _g1_rows(sample: Any, expression: str) -> Any:
    text = _policy_contract(
        _G1_COLUMNS, {"privacy": {"rowLevelPolicy": {"expression": expression}}}
    )
    base = rows_of(sample(text, rows=300, seed="g1"))
    assert any(r["n"] is None for r in base) and any(r["n"] is not None for r in base)
    return text, base


@pytest.mark.parametrize(
    "expression",
    [
        "NOT (CASE WHEN region = 'EU' THEN tier END = 'gold')",
        "NOT (CASE WHEN n > 9000000000000000000 THEN n END > 1)",
        "NOT (CASE WHEN n > 1 THEN NULL ELSE 1 END = 1)",
        "NOT (n / 0 > 1)",
        "NOT (ADD_DAYS(d, 999999999) > DATE '2000-01-01')",
        "CASE WHEN NOT n > 1 THEN 1 ELSE 0 END = 1",
        "NOT (COALESCE(n, 0) > 1)",
        "(n > 1) = (CASE WHEN id > 0 THEN FALSE END)",
    ],
)
def test_a_predicate_with_a_negation_and_a_source_of_null_besides_a_column_is_refused(
    sample: Any, expression: str
) -> None:
    text = _policy_contract(
        _G1_COLUMNS, {"privacy": {"rowLevelPolicy": {"expression": expression}}}
    )
    message = _refused(sample, text, rows=5)
    assert "privacy.rowLevelPolicy" in message and "NULL" in message


@pytest.mark.parametrize(
    ("expression", "holds"),
    [
        ("(n > 1) IN (FALSE)", lambda r: r["n"] is not None and not r["n"] > 1),
        ("(n > 1) IS NOT NULL", lambda r: r["n"] is not None),
        ("NOT (n > 1)", lambda r: r["n"] is not None and not r["n"] > 1),
        ("n NOT IN (1, 2)", lambda r: r["n"] is not None and r["n"] not in (1, 2)),
        ("n NOT BETWEEN 1 AND 2", lambda r: r["n"] is not None and not 1 <= r["n"] <= 2),
        ("b = FALSE", lambda r: r["b"] is False),
    ],
)
def test_an_accepted_predicate_with_a_negation_keeps_exactly_the_rows_sql_keeps(
    sample: Any, expression: str, holds: Any
) -> None:
    text, base = _g1_rows(sample, expression)
    shown = rows_of(sample(text, rows=300, seed="g1", view="protected"))
    assert shown == [r for r in base if holds(r)] and shown


def test_a_predicate_with_no_negation_keeps_its_value_expressions_and_its_result(
    sample: Any,
) -> None:
    expression = (
        "(CASE WHEN n > 1 THEN 1 ELSE 0 END = 1 AND ADD_DAYS(d, 1) > DATE '2000-01-01') "
        "OR COALESCE(n, 5) = 5"
    )
    text, base = _g1_rows(sample, expression)
    shown = rows_of(sample(text, rows=300, seed="g1", view="protected"))
    assert shown == [
        r
        for r in base
        if (r["n"] is not None and r["n"] > 1 and r["d"] is not None) or r["n"] is None
    ]
    assert shown


@pytest.mark.parametrize(
    "principal", ["ｇroup:Analysts", "group:Ａnalysts", "GROUP:ANALYSTS", "group:Analysts"]
)
def test_a_principal_that_folds_to_a_declared_one_is_refused_or_is_that_principal(
    sample: Any, principal: str
) -> None:
    text = _policy_contract(
        _TEXT, _restrictions({"principal": "group:Analysts", "columns": ["t"], "access": "deny"})
    )
    if principal == "group:Analysts":
        shown = sample(text, view="protected", principal=principal, rows=2)
        assert _by_name(shown["ports"][0])["t"]["changed"] is True
        return
    message = _refused(sample, text, principal=principal)
    assert "differs from a declared principal" in message and "nalysts" not in message


@pytest.mark.parametrize("mark", ["​", "️", "⁠", "﻿", "\U000e0100", "­"])
def test_a_principal_with_a_format_character_or_a_variation_selector_is_refused(
    sample: Any, mark: str
) -> None:
    text = _policy_contract(
        _TEXT, _restrictions({"principal": "group:Analysts", "columns": ["t"], "access": "deny"})
    )
    message = _refused(sample, text, code="FLX-3419", principal="group:Analysts" + mark)
    assert "principal" in message


@pytest.mark.parametrize(
    "mark",
    [
        "\u3164",  # a Hangul filler: a letter that shows nothing
        "\u115f",
        "\u1160",
        "\uffa0",
        "\u034f",  # a combining grapheme joiner, a mark that shows nothing
        "\u17b4",
        "\u2065",  # default ignorable and unassigned
        "\ufff0",
        "\U000e0080",
        "\ufdd0",  # a noncharacter
        "\ue000",  # private use
    ],
)
def test_a_principal_holding_a_character_no_name_shows_is_refused(sample: Any, mark: str) -> None:
    text = _policy_contract(
        _TEXT, _restrictions({"principal": "group:Analysts", "columns": ["t"], "access": "deny"})
    )
    message = _refused(sample, text, code="FLX-3419", principal="group:Analysts" + mark)
    assert "principal" in message


def test_a_principal_that_differs_by_a_combining_accent_is_a_different_principal(
    sample: Any,
) -> None:
    text = _policy_contract(
        _TEXT, _restrictions({"principal": "group:Analysts", "columns": ["t"], "access": "deny"})
    )
    shown = sample(text, view="protected", principal="group:Analystś", rows=3)
    assert _by_name(shown["ports"][0])["t"]["changed"] is False
    assert all("t" in row for row in rows_of(shown))


@pytest.mark.parametrize(
    "declared, asked, alike",
    [
        ("group:Analysts", "group:analysts", True),
        ("group:\uff21nalysts", "group:analysts", True),
        ("group:\ufb01nance", "group:finance", True),
        ("\u1f82" * 5, "\u03b1\u0313\u0300\u0345" * 5, True),
        ("\u03b1\u0313\u0300\u0345" * 5, "\u1f82" * 5, True),
        ("group:finance", "group:sales", False),
    ],
)
def test_two_names_are_alike_in_any_case_and_compatibility_form(
    declared: str, asked: str, alike: bool
) -> None:
    assert protect._reads_alike(declared, asked) is alike


def test_a_declared_name_too_long_to_be_the_one_asked_for_is_not_folded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folded: List[str] = []
    real = protect._fold
    monkeypatch.setattr(protect, "_fold", lambda text: folded.append(text) or real(text))
    assert not protect._reads_alike("b" + "\u0301\uff9e" * 1_000, "group:sales")
    assert folded == ["group:sales"]
