# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A contract's digest is the one the specification computes, for every contract.

The bundle validator reads a contract with its own YAML load and digests it with RFC 8785
(``flux_spec.validate.canonical_digest``); a Simulation's ``provenance.contractDigest`` must
equal that. The engine reads the contract exactly, where a number with a fraction is a
``Decimal``, so its digest of a contract is the specification's of the same document with each
``Decimal`` written as the number it is. Pinned here, for every fixture contract and for
contracts that hold decimals in the places a contract can hold one:

* the digest the writer puts in a Simulation, the one the profile request names the contract
  by and the one ``ship`` takes of the bundle's copy each equal the specification's;
* a contract without a decimal keeps the digest it had: the engine's canonical form of the
  document, and the values recorded before this was changed;
* a decimal that has no RFC 8785 spelling is refused with its code, not hashed as a string.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path
from typing import Any, List, Tuple

import pytest
import rfc8785
from flux_spec.validate import canonical_digest, load_yaml_docs

from flux_engine.author.bundle import _contract_digest
from flux_engine.cli._request import run_request
from flux_engine.core.digest import digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.seam.resolve import load_documents_exact
from flux_engine.stages.ship import _bundle_contract_digest
from flux_stats.canonical import canonicalise
from flux_stats.request import load_request_text
from tests.author.test_contract_digest_decimals import _with_target

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CONTRACTS = sorted(FIXTURES.rglob("*.fluid.yaml")) + sorted(FIXTURES.rglob("*.fluid.yml"))

#: Each spelling of a number that is a decimal to the engine's read, with where it sits.
NUMBERS = [
    "0.95",
    "1.0",
    "0.50",
    "1.0e-7",
    "1.5e+3",
    "12345678901234567890.5",
    "-0.0",
    "0.1",
    "-2.50",
    "100000000000000000000000.0",
]


def _pairs(path: Path) -> List[Tuple[Any, Any]]:
    """Each contract of *path* as the engine reads it and as the specification reads it."""
    exact = load_documents_exact(path)
    spec, error = load_yaml_docs(path)
    assert error is None, error
    assert len(exact) == len(spec)
    return [(mine, theirs) for mine, theirs in zip(exact, spec, strict=True) if "id" in mine]


def _holds_decimal(value: Any) -> bool:
    if isinstance(value, Decimal):
        return True
    if isinstance(value, dict):
        return any(_holds_decimal(item) for item in value.values())
    if isinstance(value, list):
        return any(_holds_decimal(item) for item in value)
    return False


def _contract_with(tmp_path: Path, number: str) -> Path:
    """A contract file holding *number* at the top, in a list, in a nested mapping and in a key's value."""
    text = (
        "fluidVersion: '0.7.7'\n"
        "kind: DataProduct\n"
        "id: garden.beds\n"
        f"ratio: {number}\n"
        f"ratios: [{number}, [{number}, 1], 2]\n"
        "outer:\n"
        f"  inner: {{ deep: [{{ value: {number} }}], flat: {number} }}\n"
        "exposes: []\n"
    )
    path = tmp_path / "garden.fluid.yaml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("path", CONTRACTS, ids=lambda path: str(path.relative_to(FIXTURES)))
def test_every_fixture_contract_digests_as_the_specification_does(path: Path) -> None:
    for mine, theirs in _pairs(path):
        assert _contract_digest(mine) == "sha256:" + canonical_digest(theirs)
        assert _bundle_contract_digest(path.parent, mine["id"]) == "sha256:" + canonical_digest(
            theirs
        )


@pytest.mark.parametrize("number", NUMBERS)
def test_a_contract_holding_a_decimal_digests_as_the_specification_does(
    tmp_path: Path, number: str
) -> None:
    path = _contract_with(tmp_path, number)
    ((mine, theirs),) = _pairs(path)
    assert _holds_decimal(mine)
    expected = "sha256:" + canonical_digest(theirs)
    assert _contract_digest(mine) == expected
    assert _bundle_contract_digest(tmp_path, "garden.beds") == expected


def test_the_digest_a_profile_request_names_is_the_specification_s(tmp_path: Path) -> None:
    path = tmp_path / "shop.fluid.yaml"
    path.write_text(_with_target("0.95"), encoding="utf-8")
    request = tmp_path / "shop.request.json"
    result = run_request(str(tmp_path / "bundle"), str(path), str(request))
    assert result.exit_code == 0, result.stderr
    ((_, theirs),) = _pairs(path)
    named = load_request_text(request.read_text(encoding="utf-8")).contract_digest
    assert named == "sha256:" + canonical_digest(theirs)


@pytest.mark.parametrize(
    "path",
    CONTRACTS + [Path("number") / number for number in NUMBERS],
    ids=lambda path: str(path.relative_to(FIXTURES)) if path.is_absolute() else str(path),
)
def test_flux_stats_canonical_form_with_decimals_as_numbers_is_the_specification_s(
    tmp_path: Path, path: Path
) -> None:
    # A profiler that checks a request's contract digest computes it with flux-stats alone:
    # RFC 8785 over canonicalise(contract, decimals_as_numbers=True). That must be the digest
    # the specification computes, and the one the engine writes, for every contract.
    if not path.is_absolute():
        path = _contract_with(tmp_path, path.name)
    for mine, theirs in _pairs(path):
        expected = "sha256:" + canonical_digest(theirs)
        canonical = rfc8785.dumps(canonicalise(mine, decimals_as_numbers=True))
        assert "sha256:" + hashlib.sha256(canonical).hexdigest() == expected
        assert _contract_digest(mine) == expected


def test_a_contract_without_a_decimal_keeps_its_digest() -> None:
    kept = {
        "author/orders.fluid.yaml": "fc0926b3fbff21c7a0ec4c2dd9c3f20e884e3a48784fa5191fa2c403a6ad47ac",
        "telco-fidelity/payment-recovery.fluid.yml": "b9b5ee575a8b313f6f72d039653d8be5d76e7ecc0012d7bd6ad2d37e0e60435d",
        "sample/nested-0.7.7.fluid.yaml": "a898f3c43a091ffd94090c52b242a702c36e58598f367bcfec06a137ed241f84",
        "history-window/subscriptions.fluid.yml": "883c97b08cd41026988b0d20ecbd9941a2300c2b2069ab913d1675e66368692c",
        "private-telco/telco.fluid.yaml": "1a97e72c3d506a71ee37885ebde39e3e796754b2711fe550ea937067223a6384",
    }
    for name, digest in kept.items():
        ((mine, _),) = _pairs(FIXTURES / name)
        assert _contract_digest(mine) == "sha256:" + digest


@pytest.mark.parametrize("path", CONTRACTS, ids=lambda path: str(path.relative_to(FIXTURES)))
def test_a_fixture_contract_digests_as_the_engine_s_canonical_form_does(path: Path) -> None:
    for mine, _ in _pairs(path):
        assert not _holds_decimal(mine)
        assert _contract_digest(mine) == digest_of_document(mine, subject="contract").value


def test_a_decimal_beyond_the_double_range_is_refused_with_its_code() -> None:
    document = {"id": "garden.beds", "ratio": Decimal("1.0e+400")}
    with pytest.raises(FluxError) as refused:
        _contract_digest(document)
    assert refused.value.code.code == "FLX-1003"
    assert "RFC 8785" in str(refused.value)


def test_a_decimal_that_is_not_a_number_is_refused_with_its_code() -> None:
    with pytest.raises(FluxError) as refused:
        _contract_digest({"id": "garden.beds", "ratio": Decimal("NaN")})
    assert refused.value.code.code == "FLX-1006"
