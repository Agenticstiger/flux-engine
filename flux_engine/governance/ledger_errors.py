# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Error codes raised by the privacy ledger's computation (ADR 0041).

Governance owns the 4000 band (KERNEL-SPEC section 13); ``FLX-4001`` to ``FLX-4005`` are taken, so the
ledger's refusals take the next five numbers.

This module imports nothing beyond the error catalog, so ``fluxsim explain`` and the documentation
generator can load every code without the arithmetic behind them.
"""

from __future__ import annotations

from flux_engine.core.errors import ErrorCode, register

__all__ = ["FLX_4006", "FLX_4007", "FLX_4008", "FLX_4009", "FLX_4010", "FLX_4011"]

FLX_4006: ErrorCode = register(
    "FLX-4006",
    "a ledger entry's event is one the engine cannot recompute",
    "A privacy ledger entry states its loss as one event in the vocabulary of ADR 0041 section 2: "
    "ZCDpEvent, GaussianDpEvent, DiscreteGaussianDpEvent, LaplaceDpEvent, PoissonSampledDpEvent "
    "around a GaussianDpEvent, SelfComposedDpEvent, ComposedDpEvent and EpsilonDeltaDpEvent, with "
    "every number written as a decimal string. The engine recomputes the loss from the parameters "
    "and refuses an event it cannot: an unknown class or field, a missing field, a number that is "
    "not a decimal string or not finite, a parameter that is negative or zero where it must be "
    "positive, xi other than zero, a sampling probability outside (0, 1], a count that is not a "
    "whole number of at least 1, an inner event other than a Gaussian one under Poisson sampling, "
    "nesting deeper than 8, or a decimal operation that overflows or is invalid. The same rules "
    "hold for an event built in code, and an entry's release must be a digest (sha256: and 64 "
    "lowercase hex digits). Work is bounded for the whole call, over every entry together: more "
    "than 65,536 events, more than 4 distinct Poisson-sampled (sampling probability, noise "
    "multiplier) pairs, or more than 256 distinct Laplace scales is refused before any "
    "arithmetic. Two entries that carry one release digest with different accounts (event, unit, "
    "group size or cover) are refused here too, since neither can be taken as the release's loss. "
    "A run's ledger refuses five more cases with this code, whatever floor the run must meet, "
    "since every release of the records is held to their budget: a pinned profile its reader "
    "refuses, whose parts cannot be entered; a pinned profile under approximate differential "
    "privacy with a share of its budget that names no mechanism, which the ledger could add only "
    "as an entry of its own; a generator plugin charged with a pinned profile "
    "whose account is partial, which cannot seed a generator's ledger; a generator plugin "
    "that names the pinned profile's records without listing the pinned profile's release among "
    "those it was charged with, two ledgers of one set of records that disagree; and a generator "
    "plugin charged with the pinned profile's release that names other records than it, one set "
    "of records under two names. "
    "The message names the field, never its value. Correct the event, or enter the release with "
    "the mechanism and scale it published. Nothing was written.",
)

FLX_4007: ErrorCode = register(
    "FLX-4007",
    "a ledger entry is stated at a unit the ledger cannot convert",
    "A ledger counts the loss of one unit of privacy. An entry stated at the ledger's own unit adds "
    "as it is. A ZCDpEvent entry stated at a finer unit (the same expose, followed through fewer "
    "relationships) converts to rho times k squared when the entry gives the public bound k on how "
    "many of its units one ledger unit holds (Bun and Steinke 2016, Proposition 1.9), and the "
    "conversion is printed. Any other event at another unit is refused, because Renyi DP's group "
    "property holds only at reduced orders with a factor that grows as 3^c and this ledger pins "
    "none. A unit that is neither the ledger's nor a finer one of it, a finer unit with no bound, "
    "and a bound given for the ledger's own unit are refused too. The message names the release "
    "digest. State the entry at the ledger's unit, or give the bound k for a zCDP entry at a finer "
    "unit. Nothing was written.",
)

FLX_4008: ErrorCode = register(
    "FLX-4008",
    "a stated epsilon is below what the engine recomputes",
    "A release may state the epsilon and delta of its own account, and a generator's account may "
    "state a total. The engine recomputes both. A stated epsilon is refused when it lies below "
    "every bound the engine knows for that entry alone at the stated delta: the ledger's "
    "conversion; for an event made only of zCDP-shaped parts (ZCDpEvent, GaussianDpEvent, "
    "DiscreteGaussianDpEvent, alone, self-composed or composed), the closed form "
    "rho + 2 sqrt(rho ln(1/delta)) with rho their sum; and for an event made only of "
    "LaplaceDpEvent parts, the pure-DP sum of count / noise_multiplier. A stated total is refused "
    "when it lies below the engine's composition of the entries it lists, converted at the stated "
    "delta. A stated delta that is not strictly between 0 and 1, and a stated epsilon that is not "
    "a finite number at or above zero, are refused too. The message names the release digest, or "
    "says it is the total, and names the bounds that were missed, without printing the figures of "
    "the document. State an epsilon at least as large as the engine's, or leave it out so the "
    "engine states its own. Nothing was written.",
)

FLX_4009: ErrorCode = register(
    "FLX-4009",
    "the ledger's delta cannot be split",
    "A ledger converts its Renyi DP curve at one delta, and an approximate-DP entry adds its own "
    "delta by basic composition, so the conversion keeps the ledger's delta less the sum of those "
    "entries' deltas (ADR 0041 section 4). When that leaves nothing, or less than nothing, there "
    "is no delta to convert at and the engine refuses. A ledger delta that is not a decimal "
    "string strictly between 0 and 1 is refused the same way. Raise the ledger's delta, lower "
    "the deltas of the approximate-DP entries, or enter those parts under the mechanism they "
    "published. Nothing was written.",
)

FLX_4010: ErrorCode = register(
    "FLX-4010",
    "a release or a run's ledger spends more than the records' budget",
    "Every release of one set of records shares one lifetime budget: rho 1 under zero-concentrated "
    "differential privacy, and no option raises it. Each release counts by the rho bound of its "
    "loss: the stated rho, a pure-DP epsilon squared over 2, or the bound of its noise (a Gaussian "
    "1/(2m^2), a discrete Gaussian D^2/(2s^2), a Laplace epsilon squared over 2, a Poisson-subsampled "
    "Gaussian its inner Gaussian's), a partial release too, a P4 generator with no event by its "
    "stated loss, and k^2 times at a finer unit of group k. The releases of one set of records may "
    "not spend more than rho 1, whatever floor the run must meet, and a release whose loss has no "
    "rho bound (an approximate-DP loss at a delta above 0) is refused, since it cannot be held to "
    "the budget. A Simulation's privacy.maximumLoss may only tighten the ceiling, and a ledger past "
    "it is refused too. A pinned profile or a P4 generator whose stated loss alone is past the "
    "budget is refused when plan or ship reads it, before any row is made: a rho above 1, a pure-DP "
    "epsilon above the square "
    "root of 2, an approximate-DP epsilon above the ceiling at its own delta, or a delta above "
    "1e-6. The message names the release or the ledger and the loss, never a count of the "
    "records. Release with a smaller budget, under zero-concentrated or pure DP. Nothing was "
    "written.",
)

FLX_4011: ErrorCode = register(
    "FLX-4011",
    "a privacy statement does not verify",
    "verify --statement reads a privacy statement (PRIVACY-STATEMENT-SPEC.md) signed in a DSSE "
    "envelope, bare or in a Sigstore bundle of media type application/vnd.dev.sigstore.bundle.v0.3+json, "
    "and checks it offline against the public key given with --statement-key (PEM: Ed25519, or "
    "ECDSA over P-256 or P-384). It is refused when the signature does not verify with that key, "
    "when the bundle carries a certificate (a keyless signature needs a trust root and a "
    "transparency log this reader does not hold), when the payload is not an in-toto Statement, "
    "and when the statement breaks any rule of section 5 as flux-stats's checker reads it, against "
    "the run it is checked with: the bundle's inputDigest, the plan's digest, the profile the plan "
    "pins (--profile), and the ledger the run's privacy receipt holds (receipt-ledger). A check that "
    "could not be made is named too (a name ending in -unchecked): unverifiable is refused, never "
    "passed. The message lists the names of the rules broken, never a value of the statement. "
    "Nothing was written.",
)
