---
title: "Ship with evidence"
description: "Pack a run into an evidence archive with fluxsim ship, pass the fidelity gate with a committed slice, sign the record, and use the JSON output in CI."
---

# Ship with evidence

Use this page to pack a run into an evidence archive, and to make the fidelity gate check the emitted rows against a slice of real data you hold. `fluxsim ship` runs the gate first and packs only if no emit is withheld.

## Ship the plain starter

The starter has no `fidelity` block, so the gate has nothing to check.

```console
$ fluxsim init demo
created demo with a small FLUX bundle and its FLUID contract (10 files):
...
$ cd demo
$ fluxsim run .
plan written to .flux/runs/205ba6e504c40820/plan.json (runId=205ba6e504c40820, planDigest=sha256:205ba6e504c408208fb15c5da5f96edac2f514606d6024bc19733c6c5cac90cc)
applied to .flux/runs/205ba6e504c40820 (runDigest=sha256:6c9de0409b3c2e98c435c3141f1728ff17511087cd3b39f1e87625fa5d238f06)
emitted payment_recovery_moment: 155 rows (scenario)
run 205ba6e504c40820 complete
```

These examples write the pack beside the bundle directory, so that directory keeps only its documents. Writing it inside, as the tutorial does with `-o out`, also works: `ship` leaves that output folder out of the archive.

`ship` packs the run directory as it holds it, and refuses a file the run did not write (`FLX-2123`). `sink-receipts.json` and `calibration-provenance.json` are carried as the directory holds them: nothing the run digest binds says whether the run wrote them, so they are not covered by the run digest.

```console
$ fluxsim ship . --run-id 205ba6e504c40820 -o ../out
[ok] packed ../out/demo.flux.tgz
     profile=core documents=9 files=24
     merkleRoot=sha256:...
     archive sha256:...
     in-toto statement: ../out/demo.attestation.json
...
shipped ../out/demo.flux.tgz
```

## Look inside

The output directory holds the archive and three JSON files: the manifest, a build statement and a runtime statement. Both statements are in-toto statements whose subject is the archive's SHA-256 digest.

```console
$ ls ../out
demo.attestation.json
demo.flux-manifest.json
demo.flux.tgz
demo.runtime-evidence.json
$ tar tzf ../out/demo.flux.tgz | grep -E 'EVIDENCE|manifest'
demo/flux-manifest.json
demo/run/EVIDENCE.md
```

`flux-manifest.json` lists every other file in the archive with its digest. `EVIDENCE.md` is the report. Read it straight from the archive.

An archive holds at most 10,000 files, and 256 MiB of them before compression. `ship` exits 1 for a run past either and writes no pack, since an archive that large could not be verified. The message says which limit was passed and by how much, and past 256 MiB it names the largest files. When they are the rows, plan the run again with a smaller `--scale`.

```console
$ tar xzOf ../out/demo.flux.tgz demo/run/EVIDENCE.md
# Evidence: demo

## What This Bundle Is
...
## Conformance
...
## Reproducibility

reproducibility: not-checked

## Fidelity

- `payment_recovery_moment`: no fidelity block declared
- Signature: ...

## Population

There is no target to draw: this run was shipped without a profile.

## Privacy Grade

Run grade: **P0 (assumed)**.

Patterns: **P0 assumed**, no profile was pinned and every parameter is declared by hand; **P1 checked**, a profile of aggregates under the profiler's output checks, with no formal guarantee; **P3 differentially private marginals**, a profile that states one release under differential privacy and holds only noisy statistics; **P4 differentially private model**, a model from a generator plugin whose bundle declares the account of its training; **P5 learned model, no privacy account**, a model from a generator plugin with no such account, the weakest pattern. P2 is not assigned, and the numbers are stable. The grade is the weakest of the pinned profile's and every declared generator plugin's, and is one grade for the run; a grade for each column is a later refinement.

Declared hand-written: no profile was pinned, so the engine generated the rows without reading any data; it cannot confirm that no data shaped the numbers a person typed. A check against records or their counts, where one was asked for (`--committed-slice`, `--boundary-state`), read them and changed no row. No privacy guarantee is stated.

| Expose | Column | Sensitivity | Minimum | Met |
|---|---|---|---|---|
| `payment_recovery_moment` | `subscriber_id` | none | any pattern | yes |
| `payment_recovery_moment` | `aborted_at` | none | any pattern | yes |
| `payment_recovery_moment` | `amount` | none | any pattern | yes |
| `payment_recovery_moment` | `market` | none | any pattern | yes |

## Column Provenance

This is what `apply` recorded for the run. The run's plan holds a digest of it, and `ship` checked the record against that digest; it does not work out again how each column was produced.

### `payment_recovery_moment`

4 columns: 4 copied.

- `subscriber_id` (STRING): copied from `subject.id` (named by the vertical's alias table)
- `aborted_at` (TIMESTAMP): copied from `event.time` (named by the vertical's alias table)
- `amount` (DECIMAL(18,4)): copied from `event.data.amount` (named by the vertical's alias table)
- `market` (STRING): copied from `subject.market` (named by the vertical's alias table)

## What Was Not Proven

This bundle asserts no privacy or re-identification claim about any source data, no fairness claim about any source system, and no claim about any system trained or tested using its output.

No validity claim is made (validity: not asserted): this run's predicted outcomes have not been measured against the world. In particular, the following are authored dials -- values this bundle's author declared, not values this engine fitted or measured: `temperature.campaignResponse`.

No column fell back to a type default: every column was produced by a declaration, a copy or a derivation.
```

The report records what was run and what was checked. It does not say the simulated customers match real ones. Its last section says so itself. The section before it, Column Provenance, says how each column was made, and Privacy Grade, before that, says which pattern the run's numbers rest on and what guarantee that carries; the archive also holds the same record as `run/column-provenance.json`, for a tool to read.

## Declare a fidelity block

Add a `fidelity` block to the emit. It lives in the Simulation under `extensions`, then `com.agentics.flux/1`, then `emits`, keyed by the expose id. This block asks for 64 rows, a mean amount within 50 of the real mean, and the same set of markets.

```yaml
# simulation.flux.yml
fluxVersion: "0.5.0"
kind: Simulation
id: sim-payment-recovery
name: Payment Recovery Simulation
metadata:
  owner:
    team: growth-lab
extensions:
  com.agentics.flux/1:
    emits:
      payment_recovery_moment:
        rows: 64
        fidelity:
          encoding: { fractionalBits: 16, rounding: floor }
          records: { min: 4, max: 100000 }
          columns:
            amount:
              range: { min: "1", max: "10000" }
              null: exclude
            market:
              support:
                values: ["IE", "GB", "FR", "DE"]
              maxCardinality: 8
              null: fail
            aborted_at:
              range: { min: "2026-07-01T00:00:00Z", max: "2026-09-30T23:59:59Z" }
              null: fail
          properties:
            - property: mean
              column: amount
              tolerance: { type: absolute, value: "50" }
            - property: support
              column: market
              tolerance: { type: count, max: 0 }
          budget: { maxChecksPerState: 20, maxStateAge: P30D }
          failureAction: withholdBundle
spec:
  worldRef: q3-retention-world
  fidelity: deterministic
  seed: 42
  timeBounds:
    start: "2026-07-01T00:00:00Z"
    end: "2026-09-30T23:59:59Z"
  personaRefs: [persona-pragmatic-family]
  signalRefs: [sig-payment-aborted]
  moduleRefs: [module-payment-recovery]
  emits:
    - productRef: telco.gold.payment_recovery_moment
      exposeId: payment_recovery_moment
      fluidVersion: "^0.7.3"
      provenance:
        contractDigest: "sha256:b9b5ee575a8b313f6f72d039653d8be5d76e7ecc0012d7bd6ad2d37e0e60435d"
```

Run it again. The run id is new, so the later commands read it from the run directory.

```console
$ fluxsim run .
...
emitted payment_recovery_moment: 64 rows (generator)
run ... complete
```

Read that line twice. A fidelity block makes the emit generator-driven: its rows are drawn from the declared encoding and ranges, not from the World, the Persona and the Journey that produced the 155 rows of the first run, and the label says `generator` where it said `scenario`. The amounts here come from the range `1` to `10000`, which is why the slice below has such large ones. What the gate checks is therefore the generator's rows against your slice, and a pass says nothing about the simulated customers.

## See the gate refuse

Ship without a slice. The gate withholds the emit and writes nothing.

```console
$ fluxsim ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-a   # exit 1
withheld: payment_recovery_moment
  - committed-slice.present: payment_recovery_moment declares a fidelity block; ship needs --committed-slice or --boundary-state for it
scorecard: overall 1 against what the bundle declares (covers 1 of 4 columns, 0 of 0 relationships)
  dimensions: structure 1; not measured: marginals, joint, crossTable, temporal, invariants, queries, defects
  table payment_recovery_moment: 1 (1 of 2 properties scored, 1 censored); covers 1 of 4 columns, 0 of 0 relationships
nothing was written to the output directory
FLX-8001: withheld payment_recovery_moment: committed-slice.present: ...; to fix: pass --committed-slice or --boundary-state, ...
more: fluxsim explain FLX-8001  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-8001.html
```

## Write a slice

A slice is the committed real-data sample the check is measured against. The file holds one JSON object per line. The keys are the contract's column names. Decimals are strings, such as `"42.5000"`, because a JSON float is refused. The array-per-line form of the run's own `emits/*.ndjson` is refused too. Keep the file outside the bundle directory, since the loader refuses unknown files in it. The slice must be a regular file, not a link, and `verify`, `ship` and `run` read at most `--max-slice-bytes` of it (64 MiB unless you raise it). A line that names a key twice is refused. `ship` reads every slice you give it, also for a table that declares no fidelity block, and compares its bytes with the files it packs; a slice it cannot read stops it before `ship` writes anything. With `fluxsim run --ship` that comes after the run and any `--sink` delivery.

Start with four lines that are well formed but do not match the generated rows.

```console
$ cat > ../slice.ndjson <<'EOF'
{"subscriber_id": "s-0001", "aborted_at": "2026-07-04T09:12:00Z", "amount": "42.5000", "market": "IE"}
{"subscriber_id": "s-0002", "aborted_at": "2026-07-04T11:40:00Z", "amount": "18.0000", "market": "GB"}
{"subscriber_id": "s-0003", "aborted_at": "2026-08-05T08:03:00Z", "amount": "73.2500", "market": "FR"}
{"subscriber_id": "s-0004", "aborted_at": "2026-09-05T16:55:00Z", "amount": "9.9900", "market": "DE"}
EOF
$ fluxsim ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-a --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson   # exit 1
withheld: payment_recovery_moment
  - properties.outcomes: 1 of 2 declared properties are outside their margins
  - property 000:mean:amount (mean of amount): outside the declared margin ...
scorecard: overall 1 against what the bundle declares (covers 1 of 4 columns, 0 of 0 relationships)
  dimensions: structure 1; not measured: marginals, joint, crossTable, temporal, invariants, queries, defects
  table payment_recovery_moment: 1 (1 of 2 properties scored, 1 censored); covers 1 of 4 columns, 0 of 0 relationships
nothing was written to the output directory
FLX-8001: withheld payment_recovery_moment: properties.outcomes: ...; to fix: change the numbers the bundle declares, ...
more: fluxsim explain FLX-8001  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-8001.html
```

The mean amount in this slice is far from the generated mean, so the `mean` property is outside its margin. The `support` property passed.

## See the gate pass

In real use the slice is data you hold, and you never change it to make the gate pass. The rows below are made up, only to show what a pass looks like: they have a mean amount near the generated mean.

```console
$ cat > ../slice.ndjson <<'EOF'
{"subscriber_id": "s-0001", "aborted_at": "2026-07-04T09:12:00Z", "amount": "5150.0000", "market": "IE"}
{"subscriber_id": "s-0002", "aborted_at": "2026-07-04T11:40:00Z", "amount": "5250.0000", "market": "GB"}
{"subscriber_id": "s-0003", "aborted_at": "2026-08-05T08:03:00Z", "amount": "5200.0000", "market": "FR"}
{"subscriber_id": "s-0004", "aborted_at": "2026-09-05T16:55:00Z", "amount": "5270.0000", "market": "DE"}
EOF
$ fluxsim ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-a --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson
[ok] packed ../out-a/demo.flux.tgz
...
shipped ../out-a/demo.flux.tgz
$ tar xzOf ../out-a/demo.flux.tgz demo/run/EVIDENCE.md | grep 'fidelity checked'
- `payment_recovery_moment`: fidelity checked, 2 declared properties within tolerance
```

The pass means the generated rows sit inside the declared margins against this slice. It says nothing about rows the slice does not hold.

## Write what leaves, without the slice

`ship` reads the slice itself. When the records must stay with the people who hold them, those people run `fluxsim boundary commit` on their side. It reads the bundle for the table's declarations and the slice for the records, and writes one JSON document of what may leave: the derived statistic, the commitments to the statistic and to each column, a keyed digest of the records, the state ordinal, the record count and the commitment time ([SEAM-FIDELITY-SPEC.md](../spec/SEAM-FIDELITY-SPEC.md) section 4). The document holds no record and no blinding value. The blinding value stays in the state directory, `.flux` here, which `ship` and `verify` use too, so one slice has one ordinal and one commitment whichever command forms it.

```console
$ fluxsim boundary commit . --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson -o ../state.json
wrote ../state.json
state 2 of payment_recovery_moment: 4 records, committed ...
C2 sha256:...
$ grep -E '^    "(recordCount|stateOrdinal)"' ../state.json
    "recordCount": 4,
    "stateOrdinal": 2
```

This is state 2 because the directory had already formed state 1 for the first slice above. A changed record set takes the next ordinal, and the same slice written again is the same state, with the same commitment.

The document names its format in `_schemaURL`, and a reader refuses a format or a version it does not know. The command writes format 1-1-0: read the [boundary state schema](../spec/boundary-state-1-1.schema.json) and [an example](../spec/boundary-state-1-1-example.json), whose signing key is an example key. Writing the document asks nothing of the check budget, so it can be written as often as needed, to a new name each time. A name that exists is never replaced.

```console
$ fluxsim boundary commit . --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson -o ../state.json   # exit 1
FLX-5044: a boundary document cannot be written or read -- the output ../state.json is taken, and the document is written to a new name only
more: fluxsim explain FLX-5044  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-5044.html
```

Know what the document carries before it leaves. Some of `S` is values of the data: the levels of a categorical column (the command refuses a level the bundle's declared support does not name), the keys of a grouped statistic, the exact sums and a quantile that has no bins. The slice is named by a keyed digest and the lines it was read from, never by its path. `C2` commits to `S` only. Unless the owner signs the document (below), it is a statement the owner made and nothing more.

The command opens the slice as a regular file only, so a link, a pipe, a device and a directory are refused, and it reads at most `--max-slice-bytes` of it (64 MiB unless you raise it; the file is held whole and parsed, which takes about ten times its size in memory for typical records).

## Check against the owner's document

A consumer who holds the owner's state document and not the slice gives it to `verify` in place of the records, as `--boundary-state EXPOSE_ID=FILE`, once per table. `ship` takes the same option and runs the same checks before it packs. `--boundary-state` and `--committed-slice` cannot name the same table: both for one table is a usage error.

The owner signs the document by giving `fluxsim boundary commit` a file that holds a 32-byte ed25519 seed, raw or hex, as `--signing-key`. The command prints the public half of that key, and the owner hands it to the consumer by a channel of their own. The consumer names a file holding it with `--trust-owner-key`. The key named inside the document is never what the signature is checked against.

```console
$ openssl rand -hex 32 > ../owner.key
$ fluxsim boundary commit . --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson -o ../state-signed.json --signing-key ../owner.key --json | grep -o '"publicKey": "[0-9a-f]*"' | grep -o '[0-9a-f]\{64\}' > ../owner.pub
$ fluxsim verify . --run-id $(ls -t .flux/runs | head -1) --boundary-state payment_recovery_moment=../state-signed.json --trust-owner-key ../owner.pub
$ fluxsim ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-owner --boundary-state payment_recovery_moment=../state-signed.json --trust-owner-key ../owner.pub
```

Before anything is compared, the document is checked against this run's own contract and fidelity block, and a document of format 1-0-0, which has no `C1`, is refused. With `--trust-owner-key`, every document must carry the owner's signature, name that key and verify against it. Once a `verify` passed, or a `ship` accepted every emit and every grade check passed, the consumer remembers the newest state it accepted per owner and table under `<state dir>/boundary/consumer.json`, where the state dir is `.flux` unless `--state-dir` says otherwise; a `verify` that fails or a `ship` that withholds remembers nothing. `run --verify` remembers at its verify step, whatever its later steps do. The memory does not refuse that same document again. A later check of an older state, or of a different document for the newest state under the same declarations, is refused. Without the key, the document is attributed to nobody, nothing is remembered, and the record says so. A note under the fidelity line of `verify` and `ship` says whether the document carries no signature, carries one that was not checked, or is signed by the trusted key. A table that declares no fidelity block takes no document, since nothing would be compared with it.

The state's age is measured from its commitment time to the clock of the machine that checks it. A commitment time up to five minutes ahead of that clock counts as age zero; further ahead, the state is refused as dated in the future. The full list of what is checked is in [the boundary state reference](../reference/boundary-state.md#how-verify-and-ship-take-it).

## Sign the record

Without a key, the fidelity record is signed by a key made in memory for that one invocation, and the report says that it attributes the records to no operator. To sign with your own key, give `--signing-key` a file holding a 32-byte ed25519 seed, raw or hex. With a key and nothing else, the report calls the signature self-attested.

```console
$ openssl rand -hex 32 > ../signer.key
$ fluxsim ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-b --signing-key ../signer.key --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson
[ok] packed ../out-b/demo.flux.tgz
...
$ tar xzOf ../out-b/demo.flux.tgz demo/run/EVIDENCE.md | grep Signature
- Signature: the fidelity records this ship wrote were signed with a supplied key and checked against the public half of that same key -- self-attested. ...
```

To have the gate check against a key a reader already trusts, give `--trust-key` the public half, raw or hex. The record carries it as `publicKey`.

```console
$ grep -o '"publicKey": "[0-9a-f]*"' .flux/runs/*/fidelity-record-payment_recovery_moment.json | grep -o '[0-9a-f]\{64\}' > ../trust.pub
$ fluxsim ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-c --signing-key ../signer.key --trust-key ../trust.pub --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson
[ok] packed ../out-c/demo.flux.tgz
...
$ tar xzOf ../out-c/demo.flux.tgz demo/run/EVIDENCE.md | grep Signature
- Signature: the fidelity records this ship wrote were signed with a supplied key and checked against a trust anchor supplied separately.
```

A record signed by a different key is withheld.

```console
$ openssl rand -hex 32 > ../other.key
$ fluxsim ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-d --signing-key ../other.key --trust-key ../trust.pub --committed-slice payment_recovery_moment=file://$(dirname "$PWD")/slice.ndjson   # exit 1
withheld: payment_recovery_moment
  - record.signature: the record's signature does not verify against any trusted key
scorecard: overall 1 against what the bundle declares (covers 1 of 4 columns, 0 of 0 relationships)
  dimensions: structure 1; not measured: marginals, joint, crossTable, temporal, invariants, queries, defects
  table payment_recovery_moment: 1 (1 of 2 properties scored, 1 censored); covers 1 of 4 columns, 0 of 0 relationships
nothing was written to the output directory
FLX-8001: withheld payment_recovery_moment: record.signature: ...; to fix: ship with the signing key that --trust-key names, ...
more: fluxsim explain FLX-8001  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-8001.html
```

## Score against a pinned profile

A Simulation can pin a profile, a document of aggregate statistics computed where the real data lives ([PROFILE-SPEC.md](../spec/PROFILE-SPEC.md)), in place of handing `ship` a slice. Hand the profile to every stage of the run with `--profile`. The profile stays outside the bundle directory, as the pack does here:

```text
fluxsim run . --profile ../source.profile.json --verify --ship -o ../out
```

[Score a run against a profile](./score-a-run-against-a-profile.md) writes such a profile, pins it and runs this end to end. `run --verify --ship` is the one-pass path from a bundle to a pack: the rows are drawn once.

`verify` and `ship` then compare each emit's declared properties with the profile and score the run, per property, per table, per dimension and overall ([SCORECARD-SPEC.md](../spec/SCORECARD-SPEC.md)). `verify` prints the scores under its legs:

```text
  scorecard: overall 0.9871 against profile sha256:... (covers 3 of 5 columns, 0 of 1 relationship)
    dimensions: structure 1, marginals 0.9744; not measured: joint, crossTable, temporal, invariants, queries, defects
    table payment_recovery_moment: 0.9871 (2 of 2 properties scored); covers 3 of 5 columns, 0 of 1 relationship
    shape: no flags in 3 profiled columns (no count table to test)
```

Under the scores come the shape flags ([SCORECARD-SPEC.md](../spec/SCORECARD-SPEC.md) §6). Every column the profile describes is checked, declared or not, for cells the run leaves empty, one value holding an unlikely share of the rows, a constant column, and a distinct count far from the one the profile predicts. They are in `run/scorecard.json` and `EVIDENCE.md` too. They withhold nothing unless the Simulation's `scorecard` block declares `shape: { maxFlags: n }`, which withholds a run with more than `n` flags.

A property outside its margin withholds the ship, and so does a missed threshold. The Simulation declares thresholds beside the pin:

```yaml
extensions:
  com.agentics.flux/1:
    profile:
      digest: sha256:af97633046a8c9621d32fec595dd02672bc10e3fabd98c846a2ffcd713e89361
    scorecard:
      thresholds:
        overall: { mustBeGreaterOrEqualTo: "0.95" }
      coverage:   # a floor on how much of the contract the score speaks for
        columns: "0.8"
```

A shipped pack carries the scores as `run/scorecard.json`, and `EVIDENCE.md` summarises them. A run that pins no profile is scored against what its bundle declares, when the bundle declares a property to score, and its pack carries that scorecard the same way. A run whose Simulation pins a profile is refused by `ship` without it (`FLX-3109`), and with another profile (`FLX-3110`).

## Say where each number comes from

A Simulation can declare what each number its run reads rests on: a statistic of the profile it pins, a place in the FLUID contract it emits from, an assumption with its reason, or a default ([PARAMETER-REGISTER-SPEC.md](../spec/PARAMETER-REGISTER-SPEC.md)). Each entry names a document by its id and the numbers in it by a JSON Pointer; a pointer to a mapping names every number under it, and a number no entry names is a default.

```yaml
extensions:
  com.agentics.flux/1:
    parameters:
      - document: q3-retention-world
        pointer: /spec/population/size
        source: assumption
        reason: Sized for a quick look, not taken from any subscriber count.
      - document: persona-pragmatic-family
        pointer: /spec/traits
        source: assumption
        reason: The growth team's persona workshop.
```

`plan`, `verify` and `ship` then report the shares on one line, here for the starter:

```text
parameters: 20 declared -- 0 from a profile, 9 assumed, 11 default
```

The pack carries the register as `run/parameter-register.json`, and `EVIDENCE.md` lists every assumption and its reason under "What Was Not Proven". A number from the profile cites a statistic by a pointer into the pinned profile and its definition, `statistic: { pointer: /tables/payment_recovery_moment/rowCount }` for a row count, and `plan` refuses a citation the profile does not publish ([FLX-3113](../reference/errors/FLX-3113.md)).

## Use it in CI

Put `--json` before the command name to get one JSON document. The exit status is the gate: 0 when the pack was written, 1 when an emit was withheld or the pack could not be written. In the JSON, `ok` and `exitCode` repeat it, `artifacts.withheld` lists the withheld exposes, and `artifacts.archive` is the archive path on success.

```console
$ fluxsim --json ship . --run-id $(ls -t .flux/runs | head -1) -o ../out-e > ../report.json   # exit 1
$ grep -E '"(ok|exitCode)"' ../report.json
  "exitCode": 1,
  "ok": false,
```

See the [`ship` reference](../reference/cli/ship.md), [`FLX-8001`](../reference/errors/FLX-8001.md) and [the evidence pack](../explanation/the-evidence-pack.md).

## Read next

- [The evidence pack, and what it does not claim](../explanation/the-evidence-pack.md): what a recipient can check, and what the pack leaves unsaid.
- [Score a run against a profile, in full or sampled](./score-a-run-against-a-profile.md): add the scores of a run to what you ship.
- [fluxsim ship](../reference/cli/ship.md): every argument and option.
