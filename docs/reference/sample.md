---
title: "The sample mode"
description: "What fluxsim sample and engine.sample read, make and refuse: ports, value rules, the protected view, bounds, determinism, the result document and its refusals."
---

# The sample mode

`fluxsim sample` and `flux_engine.engine.sample` make rows with the shape of a FLUID contract's ports from the contract text and a seed. This page is the reference; [Sample a contract](../how-to/sample-a-contract.md) shows it at work.

## What it reads

| Input | Rule |
|---|---|
| Contract | FLUID contract text, YAML or JSON, one document holding a mapping, whose `fluidVersion` is one of 0.7.3, 0.7.4, 0.7.5, 0.7.6 or 0.7.7 (the versions the engine's schemas cover). The text is untrusted: its size is checked first, it is read with no float, no date, and aliases and nesting bounded before it is built, and nothing in it is fetched or run. A `$ref` anywhere is refused (`FLX-3416`). The command line reads a path, or `-` for standard input; a path that is a link or not a regular file is refused as every engine read refuses one (`FLX-2117`), and one that cannot be read is `FLX-3410`. |
| Ports | Every port, or one named with `--port` (`port=`). Every port is read and checked either way, so a refusal in another port, or the columns bound, still applies; the cells and output bounds count the ports sampled. An output port is an `exposes[]` entry whose `contract.schema` (or `schema`) lists columns, named by its `exposeId`. An input stream is a `builds[]` entry whose `properties.stream` has a `schema`, named `<build id>/stream`. `--no-input-streams` (`input_streams=False`) leaves the streams out. |
| Rows | 1 up to the published maximum, per port. |
| Seed | 1 to 64 printable ASCII characters, no space. |
| As-of | An ISO date: the day dates and timestamps count back from. Without one, the start of the current UTC day, recorded in the result. |
| View | `as-produced` (the default, `--view`, `view=`) or `protected` ([the protected view](#the-protected-view)). Anything else is refused (`FLX-3419`). |
| Principal | `--principal TEXT` (`principal=`): the reader of the protected view, as the contract's policy names a principal. Text with no white space around it and no character a name does not show: no control, format, unassigned or private-use character, and no default-ignorable code point (zero-width, joiner and filler characters, variation selectors, the soft hyphen, the byte order mark), at most `maxNameCharacters` long (`FLX-3414`). It is matched to the policy's principals as exact text after Unicode canonical (NFC) normalisation, so a letter with a combining accent is another principal and reads as one no rule names; a principal that is not a declared one but equals one after compatibility (NFKC) normalisation and case folding (full-width letters, a capital for a small letter) is refused (`FLX-3415`), since it would read as one no rule names, accepted only with the protected view (`FLX-3419` names the option). |
| Deadline | Seconds, checked between chunks of rows (`FLX-3417`). Library and command line alike. |

Keys come from the contract (FLUID 0.7.7's `semantics`): a column of a primary or unique entity, or a one-column relationship key, is unique within the sample and never null. A key of several columns is kept unique by making the column of the key that holds the most values (the first in the key's order among equals) unique, refused when even it holds fewer values than rows, and every column of the key is never null. A key on a struct, array or map column is refused (`FLX-3413`).

## Value rules

- Every declared column is in every row, in declared order. Nested values are JSON objects, arrays and maps.
- A required column is never null. A nullable one is null with a fixed probability per value, 0.1, which `parameters.nullFraction` records.
- Text is `[a-z0-9]` after the column's name (`sku_mu9xhg`), and a key's is the name and its row number (`sku-17`), within any length the type declares (`varchar(n)`, `STRING(n)`, `text(n)`), at most 64 characters; a length that is not a whole number (`varchar(max)`) is refused (`FLX-3412`). A `char(n)` value is exactly `n` characters, so `char(n)` above 64 is refused (`FLX-3414`), and so are allowed values and semantic types that are not always `n` characters long (`FLX-3413`).
- Integers keep their type's width and declared range; with no range, they draw from 0 up to 999,999, and a key counts from 1. Every integer is within the JSON safe range.
- `decimal(p, s)` keeps its precision and scale (`1 <= p <= 76`, `0 <= s <= p`) and its declared range; with no range, from 0 up to 10,000. Its value is decimal text such as `"143.80"`.
- A binary floating-point column (`float`, `double`, `real` and their spellings) is drawn as a decimal on a grid of seven significant digits over its declared range, or over -1,000 to 1,000, and written as decimal text with a fixed scale for the column, never past the type's largest value (binary32 for `real`, `float4` and `float32`, binary64 otherwise). No binary float is used anywhere.
- Allowed values (`enum('a', 'b, c')` or an `enum` rule) are the only values drawn; a value may hold a comma, and a doubled quote is one quote. Each must be a value of the column's type (a real date, a decimal no finer than its scale, a float within its width's range, its maximum as usually written (`3.4028235e38`) included, a uuid in its 8-4-4-4-12 hex form), and those outside the declared range or the type's own range are left out. A decimal's allowed values are written at its scale (`"7.50"`).
- A `regex` rule in the supported subset is matched by every value: literals, `.`, classes such as `[a-z0-9_]` and `[^,]`, `\d`, `\w`, `\s`, groups, `|`, and the quantifiers `?`, `*`, `+`, `{m}`, `{m,}` and `{m,n}`, with `^` and `$` at the ends. An open repeat takes at most eight more than its minimum, and a quantifier's count is ASCII digits. The steps one value takes, which nested repeats multiply, are bounded (`maxPatternSteps`, `FLX-3420`). A value that repeats a key's earlier value, or is not NFC text, is drawn again, at most 64 times; a regex key is refused unless its pattern makes at least twice as many values as rows, so those draws never all fail. A class never makes a surrogate: `[ -\uffff]` makes text only, and every value is NFC text (a draw that is not is drawn again). `$` ends the text: a pattern where a value could go on after it (`(a$)b`, `(a$)*`) is refused, and one where it ends every value it is in (`(a$|b)`, `\d+(\.\d+$|$)`) is kept. A regex that is not NFC text is refused.
- A `range` rule is honoured for numbers, dates and timestamps, with `between A and B`, or `>=`, `>`, `<=` and `<` joined by `and`, strict ends kept. A number is ASCII decimal notation of at most 1,024 characters, with at most seven exponent digits, within `10^-1000` to `10^1000` (a zero is zero at any exponent); past that no type holds it, and it is refused. All arithmetic is on integers, so the bytes never depend on the caller's decimal context.
- Dates count back up to a year from the as-of day, timestamps up to 30 days, at the precision their type declares (0 to 9 fraction digits; `timestamp_ltz(3)` is milliseconds; three digits when none is declared). A zoned timestamp ends in `Z`; `timestamp_ntz` and the others have no offset.
- Semantic types get values that are synthetic by construction: an email on `example.com`, a phone number in `+1-555-0100` to `+1-555-0199`, a URL on `example.com`, an IPv4 address in the documentation ranges, and a uuid as a version 4 uuid. Bytes are base64 text: 8 to 16 bytes (12 to 20 for a key, whose first four count its row), exactly `n` for `binary(n)` (refused above 64, `FLX-3414`) and at most `n` for `varbinary(n)`, `bytes(n)`, `blob(n)` and `raw(n)`.
- A struct, array or map is read in the column-object notation (`fields`, `element`, `key`, `value`) or as a type string (`ARRAY<STRUCT<a INT, b STRING>>`, `MAP<STRING, INT>`), mixed at any level. An array or map holds one to three items; a map's keys are distinct.
- A nested column that declares nothing inside (`struct` with no `fields`, `array` with no `element`, `json`) is an empty container, and its column says `undeclared`. No field is invented.
- A column's `quality` rules are not evaluated, and its column says so under `notEvaluated`.
- A `validationRules`, `identifierFormat` or `semanticType` on a struct, array or map column itself is refused (`FLX-3413`); declare it on the scalar fields inside, where it is kept.
- An input stream's `key` is FLUID 0.7.7's: a `format` of `raw`, `json` or `avro-confluent`, a `schema` of columns (exactly one for `raw`) and an optional `prefix`; any other key is refused (`FLX-3410`), never dropped.
- Allowed values that repeat a value (`'1'` and `'01'` for an integer) count it once.
- `required` is `true` or `false`. A column name or a port id holds no control character, line separator, bidirectional control or noncharacter (`FLX-3412`), and a refusal's message writes any such character it quotes from the contract as its `\uXXXX` escape and is cut at 2,000 characters, and two ports never share an id (`FLX-3410`). Text holding a lone surrogate is refused (`FLX-3410`); an escaped surrogate pair, as JSON writes a character past the BMP, is that character.

## The protected view

`--view protected` makes the rows exactly as the as-produced view does, then shows them the way a port's contract lets a reader see them. The same seed gives the same base rows in both views, and the view draws nothing from the seed's streams. A sample is not a privacy tool in either view: the protected view shows what the contract's policy does to a column, so a person can check the policy, and the values it makes are illustrative.

The view reads `exposes[].policy` of each output port it samples, and the `sensitivity` of its columns. Before any row is made it checks all of it, and a policy it cannot apply is refused (`FLX-3415`, naming the port and the rule, never a value). The checks are the same whichever `fluidVersion` the contract names, because a rule the contract declares is applied, never skipped for its version.

**Rows.** `privacy.rowLevelPolicy` applies to every reader. Then `authz.rowFilters`: with no principal named, a row is kept only when every filter selects it (the least any reader sees); with a principal, only that principal's filter applies; a principal no filter names reads every row the row-level policy keeps. Every filter of a port is checked, whichever principal is asked for. A predicate is read as FLUID SQL/1 over the port's top-level scalar columns, on the rows as they were made, before any column is treated, and a row it does not select is dropped, so a port may show no row at all. The language is two-valued (a comparison with NULL is false) where a SQL row policy keeps a row only when its predicate is true, so the two are reconciled by one rule. A predicate is not monotone when it holds a negation (`NOT`, `NOT IN`, `NOT BETWEEN`, `IS DISTINCT FROM`, `IS NOT DISTINCT FROM`) or a boolean-valued expression used as anything but an operand of `AND`, `OR` or `NOT` (an operand of a comparison, `IN`, `BETWEEN` or `IS NULL`, a function argument, a `CASE` result). A monotone predicate, `AND` and `OR` over comparisons, `IN`, `BETWEEN`, `IS NULL` and `IS NOT NULL` whose operands are not boolean, keeps the two-valued result, which equals SQL's true whatever its value expressions hold. A predicate that is not monotone is accepted only when a column is its only source of NULL, so it holds no `CASE`, no NULL literal, no division, and no function or date arithmetic: otherwise it is refused (`FLX-3415`), because the view cannot match SQL's handling of NULL for it. For one that is accepted, every row in which a column it reads is null is dropped, so no NULL arises while it is evaluated and the two-valued and three-valued results are equal; this can drop more rows than SQL does for a predicate such as `n IS NULL OR NOT (m > 1)`, and never keeps a row SQL drops. A predicate text is parsed and checked once per port however many rules carry it.

**Columns**, applied in this order to a top-level column.

1. `privacy.masking` applies to every reader. `mask` keeps the first `keepFirst` (default 0) and the last `keepLast` (default 4) characters and writes every other character as `*`, its length kept; a value no longer than the two together is all `*`. `hash` is the 64 lowercase hex digits of SHA-256 over a salt and the value. `tokenize` is 32 hex digits of an HMAC-SHA256 of the value. `encrypt` is `aesgcm:v1:` and the padded base64url of a nonce, a body as long as the value and a 16-byte tag, with the column's name bound in; every byte is a keyed digest of the value, so nothing can be decrypted from it. The salt and keys are stand-ins derived from the sample's seed in a domain of their own: the contract's `saltEnv` and `keyEnv` are never read, and `encrypt` is a keyed transformation, not encryption. Null stays null. A column has one masking rule.
2. `authz.columnRestrictions`: a column any restriction names is restricted. With no principal it is withheld. With a principal, among the restrictions that name that principal and column a deny beats a mask and a mask beats an allow; when none names the principal and some allow names the column, it is withheld; otherwise it is shown. A mask is `last_four` (`XXXXX` and the last four characters), `first_four` (the first four characters and `XXXXX`) or `nullify` (null); a value of four characters or fewer under `last_four` or `first_four` is hashed as in step 1. It applies after step 1.
3. `sensitivity`: a column, or any struct member, element, key or value inside it, that is `confidential`, `restricted`, `pii`, `phi` or `cleartext`, and that no masking rule or restriction mask treats in this view, is withheld.

A withheld column stays in the port's `columns`, with its change, and is absent from every row. An input stream has no policy: only step 3 applies to its value and key columns, and its records are laid out from the rows that remain, so a withheld column leaves no trace in a partition or a timestamp.

**Refused (`FLX-3415`).** A masking strategy that is unknown or `k_anonymity`; a params key outside `saltEnv`, `keyEnv`, `keepFirst` and `keepLast`, a `saltEnv` or `keyEnv` that is not text, or a `keepFirst` or `keepLast` that is not a whole number from 0 to `maxKeepCharacters`; a masking rule or restriction that names a column the port does not have; `mask`, `hash`, `tokenize`, `encrypt`, `last_four` or `first_four` on a column that is not a text scalar; a second masking rule for one column; a restriction with a principal that is not text, an `access` that is not `allow`, `deny` or `mask`, a `mask` that is not `last_four`, `first_four` or `nullify`, `access: mask` with no `mask`, or a `mask` with `allow` or `deny`; two row filters for one principal; a principal asked for that equals a declared one only after compatibility (NFKC) normalisation and case folding; a `where` or `rowLevelPolicy.expression` that is not a predicate over the port's top-level scalar columns (a relationship, an aggregate, a window, an unknown column or a column of a nested type is refused); a `sensitivity` that is not one of FLUID's levels; a key that FLUID's policy does not define, in the policy, `privacy`, `authz`, a masking rule, a restriction, a row filter or the row-level policy (so a misspelt `columnRestriction` is refused, not read as no restriction); and a policy value of the wrong shape. A policy list is at most `maxPolicyEntries` long (`FLX-3414`). A key FLUID defines that the view does not model (see below) is accepted and not applied.

**Not modelled.** Who may read the port at all (`authz.readers`, an access policy's membership), `classification`, `maskAtIngest` and identifier formats. A principal's logical name is matched as text.

**Reported.** `view` is the view asked for, and in the protected view `principal` (text or null) and a `protection` object that says the hash, token and encrypt values are illustrative. A changed top-level column has `changed: true` and `change`: `by` (`masking`, `restriction` or `sensitivity`, the last rule applied) and `as` (the strategy, the mask or `withheld`). A port has `rowCount`, the rows it shows, and `protection`: the row filters applied, each by its position in `authz.rowFilters` (`rowFilters[3]`), with its name after a colon (`rowFilters[3]:gold_rows`) only when the name has FLUID's form, never a principal's text, and whether the row-level policy applied. The port's `digest` is over the rows shown. The options in `reproducibility` record the view and the principal. The text output (without `--json`) of the protected view starts with a line naming the view and whether a principal was given (never its text) and a line saying the hash, token and encrypt values are illustrative, and a port's header line ends with the columns it withheld, as a JSON list; the text output of the as-produced view is as it was.

## Refusals

What the mode cannot honour, it refuses before it makes a row, and each refusal has its code and its `fluxsim explain` page.

| Code | Refused |
|---|---|
| [FLX-3410](./errors/FLX-3410.md) | Text that is not a FLUID contract it reads, or a FLUID version it does not. |
| [FLX-3411](./errors/FLX-3411.md) | A port the contract does not have. |
| [FLX-3412](./errors/FLX-3412.md) | A column type it makes no values for. |
| [FLX-3413](./errors/FLX-3413.md) | A declared constraint it cannot honour. |
| [FLX-3414](./errors/FLX-3414.md) | A request past a published bound. |
| [FLX-3415](./errors/FLX-3415.md) | A policy the protected view cannot apply. |
| [FLX-3416](./errors/FLX-3416.md) | A `$ref`. |
| [FLX-3417](./errors/FLX-3417.md) | A deadline that passed. |
| [FLX-3418](./errors/FLX-3418.md) | A contract with no port to sample. |
| [FLX-3419](./errors/FLX-3419.md) | An option that is not usable, a `--principal` without `--view protected` included. |
| [FLX-3420](./errors/FLX-3420.md) | A `regex` rule whose one value takes more steps than `maxPatternSteps`, or a request whose regex values take more than `maxPatternWork`. |

## Bounds

`fluxsim describe --self --json` publishes them under `sample.bounds`.

| Bound | Value |
|---|---|
| `maxRows` | 10,000 rows per port |
| `maxCells` | 1,000,000: rows times every sampled port's leaf columns, a collection counted at its largest, a stream's envelope included |
| `maxColumns` | 10,000 columns read, every struct member, element, key and value counted |
| `maxOutputBytes` | 67,108,864 bytes the rows may take as JSON, compact or in the indented `--json` document with every character past ASCII escaped, estimated from the declarations before any row is made |
| `maxNameCharacters` | 1,024 characters in a column name or a port id |
| `maxTypeDepth` | 16 levels of a type, its scalar counted: `INT` is one, `ARRAY<INT>` two |
| `maxDocumentDepth` | 64 levels of document nesting (`FLX-3410`, as every bounded read refuses) |
| `maxDocumentValues` | 250,000 values, aliases written out (`FLX-3410`) |
| `maxTextBytes` | 1,048,576 bytes of contract text, a quarter of a bundle file's cap: reading the text is the one step no deadline interrupts, and it takes time in proportion to the bytes |
| `maxAllowedValues` | 1,000 allowed values in one column's list, counted by its commas before the list is read |
| `maxSeedCharacters` | 64 |
| `collectionMin`, `collectionMax` | 1 and 3 items in an array or a map |
| `maxTextLength` | 64 characters of text made from a type alone (a regex's values are bounded by `maxPatternLength`, allowed values are as listed) |
| `maxPatternLength` | 256 characters, a regex's longest match and its text (`FLX-3413`) |
| `maxPatternSteps` | 1,024 steps to make one value of a regex |
| `maxPatternWork` | 16,000,000 steps for every regex value of a request together: rows times each sampled port's regex steps per row (`FLX-3420`) |
| `maxKeepCharacters` | 64 characters a masking rule's `keepFirst` or `keepLast` may keep (`FLX-3415`) |
| `maxPolicyEntries` | 1,000 entries in one policy list of one port: masking rules, column restrictions, row filters (`FLX-3414`) |
| `maxPredicateText` | 200,000 code points of predicate text, each distinct text of a port once, over the ports sampled; checked before any is parsed (`FLX-3414`) |
| `maxPredicateWork` | 10,000,000: rows times the code points of the distinct predicate texts one row is judged by, over the ports sampled (`FLX-3414`) |
| `nullFraction` | 0.1 |
| `streamPartitions` | 3 |
| `chunkRows` | 256 cells between deadline checks: 256 rows of a scalar column, fewer of a wide struct or a collection |

## Determinism

The same contract text, seed, rows, port, `input_streams`, view, principal, as-of day and sample-mode version give byte-identical results on every operating system and supported Python. Each column draws from its own stream on the engine's seed tree, addressed by its port and its path, so adding a column moves no other column, and the first rows of a sample do not depend on how many were asked for. An input stream's offsets, and the timestamps counted back from the as-of day, are the exception: they are laid out over the whole sample, so they change with the rows asked for, while each record's key, value, headers and partition do not. The protected view keeps to that: its stand-in salt and keys come from the seed, and it draws nothing from the streams the rows are made with, so a seed gives the same base rows in both views. `sampleModeVersion` is the sample mode's own version: it covers the rows, records and digests, and a change that moves a sample's bytes bumps it. The document's other keys, the protected view's among them, follow the [result format](../spec/RESULT-SPEC.md) version, so the protected view did not bump it: the as-produced rows and digests are byte for byte what they were.

## The result

`--json` prints the versioned result document ([RESULT-SPEC](../spec/RESULT-SPEC.md)), whose artifacts follow [result-sample-1.schema.json](../spec/result-sample-1.schema.json): `sampleModeVersion`; `view` (`as-produced` or `protected`, and in the protected view `principal` and `protection`); `scope`; `reproducibility` (seed, as-of day, engine version, sample-mode version, FLUID version, the contract text's digest, and the options); `parameters` (rows, the null fraction, the collection bounds, the stream partitions and the counted cells); and `ports`, each with its id, kind, columns (with nested `fields`, `element`, `key` and `value`, and in the protected view a `change` on each changed column), its `rowCount` and, in the protected view, its `protection`, its rows (an output port) or records (an input stream, with `keyColumns` and the `envelope` note), and its `digest`: SHA-256 over the RFC 8785 canonical JSON of its rows or records. Without `--json`, the command prints a `#` line per port, naming its id as a JSON string, and its rows, one JSON document per line.

The output holds nothing from the host: no path, environment variable or host name.
