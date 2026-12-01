# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Write the reference figures the privacy ledger's tests compare against (ADR 0041, section 11).

For each case below the script builds the event in Google's ``dp-accounting`` 0.7.0 (Apache-2.0)
and records what two of its accountants say about it at the case's delta: the ``RdpAccountant``'s
``get_epsilon_and_optimal_order`` and, where it supports the events, the ``PLDAccountant``'s
``get_epsilon``. Floats are written with ``repr`` so no digit is lost, beside the library version and
the Python version.

Run it only in an isolated environment, and never add the library to ``uv.lock``. The date after
``--exclude-newer`` makes the library's own dependencies resolve the same way later::

    uv run -q --isolated --no-project --python 3.12 --exclude-newer 2026-11-30 \\
        --with dp-accounting==0.7.0 python -I scripts/ledger_oracle.py \\
        tests/vectors/privacy-ledger-oracle.json

dp-accounting 0.7.0 pins ``typing-extensions~=4.9.0``, ``attrs<24`` and ``dm-tree~=0.1.8`` (which has
no wheel past CPython 3.12), none of which the engine's lock can resolve, so the library cannot be a
dependency group. The engine imports nothing from it; only the committed output is read, and the
comparisons are in ``tests/governance/test_ledger.py``.
"""

from __future__ import annotations

import json
import platform
import sys
from importlib import metadata
from typing import Any

from dp_accounting import dp_event, pld, rdp


def _event(document: dict[str, Any]) -> Any:
    """Build the library's event from the ledger's document form (numbers as decimal strings)."""
    name = document["class_name"]
    if name == "ZCDpEvent":
        return dp_event.ZCDpEvent(rho=float(document["rho"]))
    if name == "GaussianDpEvent":
        return dp_event.GaussianDpEvent(noise_multiplier=float(document["noise_multiplier"]))
    if name == "DiscreteGaussianDpEvent":
        return dp_event.DiscreteGaussianDpEvent(
            sigma=float(document["sigma"]), sensitivity=float(document.get("sensitivity", "1"))
        )
    if name == "LaplaceDpEvent":
        return dp_event.LaplaceDpEvent(noise_multiplier=float(document["noise_multiplier"]))
    if name == "PoissonSampledDpEvent":
        return dp_event.PoissonSampledDpEvent(
            sampling_probability=float(document["sampling_probability"]),
            event=_event(document["event"]),
        )
    if name == "SelfComposedDpEvent":
        return dp_event.SelfComposedDpEvent(
            event=_event(document["event"]), count=int(document["count"])
        )
    if name == "ComposedDpEvent":
        return dp_event.ComposedDpEvent([_event(member) for member in document["events"]])
    if name == "EpsilonDeltaDpEvent":
        return dp_event.EpsilonDeltaDpEvent(
            epsilon=float(document["epsilon"]), delta=float(document["delta"])
        )
    raise ValueError(name)


def _zc(rho: str) -> dict[str, Any]:
    return {"class_name": "ZCDpEvent", "rho": rho}


def _gauss(sigma: str) -> dict[str, Any]:
    return {"class_name": "GaussianDpEvent", "noise_multiplier": sigma}


def _repeat(event: dict[str, Any], count: int) -> dict[str, Any]:
    return {"class_name": "SelfComposedDpEvent", "event": event, "count": str(count)}


def _poisson(q: str, sigma: str, count: int) -> dict[str, Any]:
    event = {
        "class_name": "PoissonSampledDpEvent",
        "sampling_probability": q,
        "event": _gauss(sigma),
    }
    return _repeat(event, count)


def _laplace(scale: str, count: int) -> dict[str, Any]:
    return _repeat({"class_name": "LaplaceDpEvent", "noise_multiplier": scale}, count)


def _discrete(sigma: str, sensitivity: str, count: int) -> dict[str, Any]:
    event = {"class_name": "DiscreteGaussianDpEvent", "sigma": sigma, "sensitivity": sensitivity}
    return _repeat(event, count)


#: ``(name, document, delta)``. A document that is a ``ComposedDpEvent`` at the top is a ledger of
#: one entry for each member.
CASES: list[tuple[str, dict[str, Any], str]] = [
    ("zcdp_rho_1_at_1e-5", _zc("1"), "1e-5"),
    ("zcdp_rho_0.25_at_1e-5", _zc("0.25"), "1e-5"),
    ("zcdp_rho_0.08_at_1e-6", _zc("0.08"), "1e-6"),
    ("zcdp_rho_0.02_at_1e-6", _zc("0.02"), "1e-6"),
    ("zcdp_rho_2_at_1e-9", _zc("2"), "1e-9"),
    ("zcdp_rho_1e-7_at_1e-5", _zc("1e-7"), "1e-5"),
    (
        "mixed_zcdp_0.25_epsilon_delta_0.5_1e-7_at_1e-5",
        {
            "class_name": "ComposedDpEvent",
            "events": [
                _zc("0.25"),
                {"class_name": "EpsilonDeltaDpEvent", "epsilon": "0.5", "delta": "1e-7"},
            ],
        },
        "1e-5",
    ),
    ("gaussian_sigma_1_count_1_at_1e-5", _repeat(_gauss("1"), 1), "1e-5"),
    ("gaussian_sigma_2_count_100_at_1e-6", _repeat(_gauss("2"), 100), "1e-6"),
    ("gaussian_sigma_0.7_count_10_at_1e-5", _repeat(_gauss("0.7"), 10), "1e-5"),
    ("discrete_gaussian_sigma_3_count_10_at_1e-5", _discrete("3", "1", 10), "1e-5"),
    ("discrete_gaussian_sigma_2_sensitivity_2_count_5_at_1e-6", _discrete("2", "2", 5), "1e-6"),
    ("laplace_b_1_count_1_at_1e-5", _laplace("1", 1), "1e-5"),
    ("laplace_b_1_count_50_at_1e-5", _laplace("1", 50), "1e-5"),
    ("laplace_b_2_count_1_at_1e-5", _laplace("2", 1), "1e-5"),
    ("laplace_b_2_count_50_at_1e-5", _laplace("2", 50), "1e-5"),
    ("laplace_b_10_count_1_at_1e-5", _laplace("10", 1), "1e-5"),
    ("laplace_b_10_count_50_at_1e-5", _laplace("10", 50), "1e-5"),
    ("poisson_q_0.01_sigma_1_count_1000_at_1e-5", _poisson("0.01", "1", 1000), "1e-5"),
    ("poisson_q_0.001_sigma_0.8_count_10000_at_1e-5", _poisson("0.001", "0.8", 10000), "1e-5"),
    ("poisson_q_0.1_sigma_2_count_100_at_1e-5", _poisson("0.1", "2", 100), "1e-5"),
    ("poisson_q_0.5_sigma_3_count_10_at_1e-5", _poisson("0.5", "3", 10), "1e-5"),
    ("poisson_q_1_sigma_2_count_5_at_1e-5", _poisson("1", "2", 5), "1e-5"),
]


def _rdp(event: Any, delta: float) -> dict[str, str]:
    accountant = rdp.RdpAccountant()
    accountant.compose(event)
    epsilon, order = accountant.get_epsilon_and_optimal_order(delta)
    return {"epsilon": repr(float(epsilon)), "order": repr(float(order))}


def _pld(event: Any, delta: float) -> dict[str, str] | None:
    accountant = pld.PLDAccountant()
    if not accountant.supports(event):
        return None
    accountant.compose(event)
    return {"epsilon": repr(float(accountant.get_epsilon(delta)))}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: ledger_oracle.py OUT.json", file=sys.stderr)
        return 2
    cases = []
    for name, document, delta in CASES:
        event = _event(document)
        cases.append(
            {
                "name": name,
                "document": document,
                "delta": delta,
                "rdp": _rdp(event, float(delta)),
                "pld": _pld(event, float(delta)),
            }
        )
    out = {
        "library": "dp-accounting",
        "library_version": metadata.version("dp-accounting"),
        "python_version": platform.python_version(),
        "command": (
            "uv run -q --isolated --no-project --python 3.12 --exclude-newer 2026-11-30 "
            "--with dp-accounting==0.7.0 python -I scripts/ledger_oracle.py "
            "tests/vectors/privacy-ledger-oracle.json"
        ),
        "cases": cases,
    }
    with open(argv[1], "w", encoding="utf-8") as handle:
        json.dump(out, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
