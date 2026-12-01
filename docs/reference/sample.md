---
title: "The sample mode"
description: "What fluxsim sample and engine.sample read, make and refuse: ports, value rules, bounds, determinism, the result document and its refusals."
---

# The sample mode

`fluxsim sample` and `flux_engine.engine.sample` make rows with the shape of a FLUID contract's ports from the contract text and a seed. This page is the reference; [Sample a contract](../how-to/sample-a-contract.md) shows it at work.

## What it reads

| Input | Rule |
|---|---|
| Contract | FLUID contract text, YAML or JSON, one document holding a mapping, whose `fluidVersion` is one of 0.7.3, 0.7.4, 0.7.5, 0.7.6 or 0.7.7 (the versions the engine's schemas cover). The text is untrusted: its size is checked first, it is read with no float, no date, and aliases and nesting bounded before it is built, and nothing in it is fetched or run. A `$ref` anywhere is refused (`FLX-3416`). |
| Ports | Every port, or one named with `--port` (`port=`). An output port is an `exposes[]` entry whose `contract.schema` (or `schema`) lists columns, named by its `exposeId`. An input stream is a `builds[]` entry whose `properties.stream` has a `schema`, named `<build id>/stream`. `--no-input-streams` (`input_streams=False`) leaves the streams out. |
| Rows | 1 up to the published maximum, per port. |
| Seed | 1 to 64 printable ASCII characters, no space. |
| As-of | An ISO date: the day dates and timestamps count back from. Without one, the start of the current UTC day, recorded in the result. |
| Deadline | Seconds, checked between chunks of rows (`FLX-3417`). Library and command line alike. |

Keys come from the contract (FLUID 0.7.7's `semantics`): a column of a primary or unique entity, or of a relationship's key, is unique within the sample and never null.

## Value rules

- Every declared column is in every row, in declared order. Nested values are JSON objects, arrays and maps.
- A required column is never null. A nullable one is null at a fixed fraction, 0.1, which `parameters.nullFraction` records.
- Text is `[a-z0-9]` after the column's name (`sku_mu9xhg`), within `varchar(n)` and exactly `char(n)`, at most 64 characters.
- Integers keep their type's width and declared range; with no range, they draw from 0 up to 999,999, and a key counts from 1. Every integer is within the JSON safe range.
- `decimal(p, s)` keeps its precision and scale (`1 <= p`, `0 <= s <= p`) and its declared range; with no range, from 0 up to 10,000. Its value is decimal text such as `"143.80"`.
- A binary floating-point column (`float`, `double`, `real` and their spellings) is drawn as a decimal on a grid of seven significant digits over its declared range, or over -1,000 to 1,000, and written as decimal text with a fixed scale for the column. No binary float is used anywhere.
- Allowed values (`enum('a', 'b, c')` or an `enum` rule) are the only values drawn; a value may hold a comma, and a doubled quote is one quote.
- A `regex` rule in the supported subset is matched by every value: literals, `.`, classes such as `[a-z0-9_]` and `[^,]`, `\d`, `\w`, `\s`, groups, `|`, and the quantifiers `?`, `*`, `+`, `{m}`, `{m,}` and `{m,n}`, with `^` and `$` at the ends. An open repeat takes at most eight more than its minimum.
- A `range` rule is honoured for numbers, dates and timestamps, with `between A and B`, or `>=`, `>`, `<=` and `<` joined by `and`.
- Dates count back up to a year from the as-of day, timestamps up to 30 days, at the precision their type declares (`timestamp_ltz(3)` is milliseconds; three digits when none is declared). A zoned timestamp ends in `Z`; `timestamp_ntz` and the others have no offset.
- Semantic types get values that are synthetic by construction: an email on `example.com`, a phone number in `+1-555-0100` to `+1-555-0199`, a URL on `example.com`, an IPv4 address in the documentation ranges, and a uuid as a version 4 uuid. Bytes are base64 text.
- A struct, array or map is read in the column-object notation (`fields`, `element`, `key`, `value`) or as a type string (`ARRAY<STRUCT<a INT, b STRING>>`, `MAP<STRING, INT>`), mixed at any level. An array or map holds one to three items; a map's keys are distinct.
- A nested column that declares nothing inside (`struct` with no `fields`, `array` with no `element`, `json`) is an empty container, and its column says `undeclared`. No field is invented.
- A column's `quality` rules are not evaluated, and its column says so under `notEvaluated`.

## Refusals

What the mode cannot honour, it refuses before it makes a row, and each refusal has its code and its `fluxsim explain` page.

| Code | Refused |
|---|---|
| [FLX-3410](./errors/FLX-3410.md) | Text that is not a FLUID contract it reads, or a FLUID version it does not. |
| [FLX-3411](./errors/FLX-3411.md) | A port the contract does not have. |
| [FLX-3412](./errors/FLX-3412.md) | A column type it makes no values for. |
| [FLX-3413](./errors/FLX-3413.md) | A declared constraint it cannot honour. |
| [FLX-3414](./errors/FLX-3414.md) | A request past a published bound. |
| [FLX-3416](./errors/FLX-3416.md) | A `$ref`. |
| [FLX-3417](./errors/FLX-3417.md) | A deadline that passed. |
| [FLX-3418](./errors/FLX-3418.md) | A contract with no port to sample. |
| [FLX-3419](./errors/FLX-3419.md) | An option that is not usable. |

## Bounds

`fluxsim describe --self --json` publishes them under `sample.bounds`.

| Bound | Value |
|---|---|
| `maxRows` | 10,000 rows per port |
| `maxCells` | 1,000,000: rows times every sampled port's leaf columns, a collection counted at its largest, a stream's envelope included |
| `maxTypeDepth` | 16 levels of type nesting |
| `maxDocumentDepth` | 64 levels of document nesting |
| `maxDocumentValues` | 1,000,000 values, aliases written out |
| `maxTextBytes` | 4,194,304 bytes of contract text, a bundle file's cap |
| `maxSeedCharacters` | 64 |
| `collectionMin`, `collectionMax` | 1 and 3 items in an array or a map |
| `maxTextLength` | 64 characters of made text |
| `maxPatternLength` | 256 characters, a regex's longest match |
| `nullFraction` | 0.1 |
| `streamPartitions` | 3 |
| `chunkRows` | 256 rows between deadline checks |

## Determinism

The same contract text, seed, rows, port, `input_streams`, as-of day and sample-mode version give byte-identical results on every operating system and supported Python. Each column draws from its own stream on the engine's seed tree, addressed by its port and its path, so adding a column moves no other column, and the first rows of a sample do not depend on how many were asked for. `sampleModeVersion` is the sample mode's own version, and a change that moves a sample's bytes bumps it.

## The result

`--json` prints the versioned result document ([RESULT-SPEC](../spec/RESULT-SPEC.md)), whose artifacts follow [result-sample-1.schema.json](../spec/result-sample-1.schema.json): `sampleModeVersion`; `view` (`as-produced`); `scope`; `reproducibility` (seed, as-of day, engine version, sample-mode version, FLUID version, the contract text's digest, and the options); `parameters` (rows, the null fraction, the collection bounds, the stream partitions and the counted cells); and `ports`, each with its id, kind, columns (with nested `fields`, `element`, `key` and `value`), its rows (an output port) or records (an input stream, with `keyColumns` and the `envelope` note), and its `digest`: SHA-256 over the RFC 8785 canonical JSON of its rows or records. Without `--json`, the command prints a `#` line per port and its rows, one JSON document per line.

The output holds nothing from the host: no path, environment variable or host name.
