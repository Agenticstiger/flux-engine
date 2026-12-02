# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The refusals of ``fluxsim sample``: ``FLX-3410`` to ``FLX-3420``.

One code for each reason a sample is refused, so a host can branch on the code and a person
can read ``fluxsim explain`` for it. Each message names what it refuses (a column, a type, a
port, a bound and its limit) and never a value drawn from anywhere. The protected view
registers its own code in this block when it lands.
"""

from __future__ import annotations

from flux_engine.core.errors import ErrorCode, register

__all__ = [
    "FLX_3410",
    "FLX_3411",
    "FLX_3412",
    "FLX_3413",
    "FLX_3414",
    "FLX_3416",
    "FLX_3417",
    "FLX_3418",
    "FLX_3419",
    "FLX_3420",
]

FLX_3410: ErrorCode = register(
    "FLX-3410",
    "the text is not a FLUID contract fluxsim sample can read",
    "`fluxsim sample` reads one FLUID contract, in YAML or JSON, whose `fluidVersion` is one "
    "the engine's schemas cover (`fluxsim describe --self` lists them under `sample`). The text "
    "must be one document holding a mapping; each port's schema must be a list of columns, "
    "each with a `name` and a `type` that are text. The message names the line, the part or "
    "the version it could not read. The text is read with no alias, merge key or nesting past "
    "the published bounds, and nothing in it is run or fetched.",
)

FLX_3411: ErrorCode = register(
    "FLX-3411",
    "the contract has no port by that name",
    "`--port ID` names one port: an output port by its `exposeId`, or an input stream as "
    "`<build id>/stream`. The message lists the ports the contract has. Leave `--port` out to "
    "sample every port.",
)

FLX_3412: ErrorCode = register(
    "FLX-3412",
    "a column's type is one fluxsim sample does not make values for",
    "A sample makes values for the scalar FLUID types (text, integers, `decimal(p, s)`, binary "
    "floating point drawn as decimals, booleans, dates, timestamps, uuids and bytes) and for "
    "structs, arrays and maps in either notation, the column-object one (`fields`, `element`, "
    "`key`, `value`) or the type string (`ARRAY<STRUCT<a INT>>`). It refuses a time of day, an "
    "interval, a geospatial type and a sketch, a `decimal` without a precision and a scale or "
    "with a scale outside `0 <= s <= p`, a type string it cannot read, and a column name holding "
    "a control separator. The message names the column, by its path, and the type as written.",
)

FLX_3413: ErrorCode = register(
    "FLX-3413",
    "a column declares a constraint fluxsim sample cannot honour",
    "No sampled value breaks a declared constraint, so a constraint the mode cannot honour is "
    "refused instead: a `validationRules` entry of type `custom`, a `regex` outside the "
    "supported subset (literals, `.`, classes such as `[a-z0-9]`, `\\d`, `\\w`, `\\s`, groups, "
    "`|`, and the quantifiers `?`, `*`, `+`, `{m}` and `{m,n}`), a `range` it cannot read for "
    "the column's type, an allowed-value list it cannot read, an `identifierFormat`, a range "
    "holding no value, and a unique column whose type or range holds fewer values than the rows "
    "asked for. The message names the column and the constraint.",
)

FLX_3414: ErrorCode = register(
    "FLX-3414",
    "a sample request is past a published bound",
    "Every bound is published by `fluxsim describe --self` under `sample.bounds`, and checked "
    "before anything is made: the rows per port, the cells of the whole request (rows times "
    "every port's leaf columns, a collection counted at its largest size), the columns read "
    "(every struct member, element, key and value counted), the bytes the rows may take "
    "as JSON (estimated from the declared types, names and allowed values), the nesting depth "
    "of a type, the length of a column name, a port id, a fixed-length text type and the seed, "
    "and the size of the contract text. The message states the value and the limit. Ask for "
    "fewer rows; `--port` lowers the cells, output and regex work of a request, while every "
    "port is still read and counted against the columns bound.",
)

FLX_3416: ErrorCode = register(
    "FLX-3416",
    "the contract holds a $ref, which fluxsim sample does not follow",
    "A sample is made from the contract text alone: no file is read and no URL fetched, so a "
    "`$ref` anywhere in the contract is refused rather than followed or skipped. Inline what "
    "it points to, then sample again. The message names where the `$ref` is.",
)

FLX_3417: ErrorCode = register(
    "FLX-3417",
    "the sample's deadline passed",
    "A sample with a deadline is made in chunks of rows, and stops between two chunks once the "
    "deadline has passed; nothing partial is returned. Raise the deadline, ask for fewer rows, "
    "or sample one port. The deadline is checked between chunks, so a host that must stop a "
    "sample at a hard limit still enforces it from outside.",
)

FLX_3418: ErrorCode = register(
    "FLX-3418",
    "the contract has no port to sample",
    "A sample is made of output ports (`exposes[]` whose `contract.schema` lists columns) and, "
    "unless `--no-input-streams` is given, of input streams (`builds[].properties.stream` with "
    "a `schema`). The contract has none of either.",
)

FLX_3419: ErrorCode = register(
    "FLX-3419",
    "an option of the sample request is not usable",
    "`--rows` is a whole number, `--seed` is printable ASCII characters with no space (its "
    "length is a published bound, `FLX-3414`), `--as-of` is an ISO date such as `2026-01-31`, "
    "and `--deadline` is a finite number of seconds above zero. The message names the option.",
)

FLX_3420: ErrorCode = register(
    "FLX-3420",
    "a regex rule costs more steps per value than fluxsim sample spends",
    "A `regex` rule's value is made by walking its pattern, and nested repeats multiply: "
    "`((a?){1000}){1000}` visits a million nodes for every value, however short the value is. "
    "The steps one value can take are counted when the rule is read, before anything is made, "
    "and a rule past the published bound (`fluxsim describe --self`, `sample.bounds`) is refused, "
    "as is a request whose regex values take more steps together than the published work "
    "bound. The message names the column, or the sample as a whole, and the steps. Write the pattern with "
    "fewer nested repeats, or ask for fewer rows.",
)
