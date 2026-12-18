---
title: "Sample a contract"
description: "Make a few thousand rows with the exact shape of a FLUID contract's ports, from the contract alone, in about a second, and reproduce them byte for byte."
---

# Sample a contract

Use this page when you have a FLUID contract and want to see rows with its shape: its columns, types, nesting, input streams and declared constraints. `fluxsim sample` makes them from the contract text and a seed, with no profile, bundle or run. The rows show shape only. They are not realistic data, not evidence about the real world, and not a privacy tool; for those, write a bundle from a profile and run it ([Write a bundle from a profile](./write-a-bundle-from-a-profile.md)).

## Sample every port

Here is a small contract: a table of garden plants, keyed by `plant_id`, with allowed values, a range, a date and an array.

```yaml
# plants.fluid.yaml
fluidVersion: "0.7.7"
kind: DataProduct
id: garden.plants
name: Garden plants
exposes:
  - exposeId: plants
    kind: table
    contract:
      schema:
        - name: plant_id
          type: bigint
          required: true
        - name: bed
          type: "enum('North', 'South, by the wall')"
          required: true
        - name: height_cm
          type: decimal(5,1)
          validationRules:
            - type: range
              constraint: "between 0 and 300"
        - name: planted_on
          type: date
          required: true
        - name: tags
          type: "ARRAY<STRING>"
    semantics:
      entities:
        - name: plant
          type: primary
          expr: plant_id
```

Sample it. Each port starts with a `#` line naming it, its row count and the digest of its rows, and each row follows as one JSON document:

```console
$ fluxsim sample plants.fluid.yaml --rows 3 --seed demo --as-of 2026-01-31
# output "plants": 3 rows, sha256:32bbb16f6c033a885a005ee79487d40a9592d9361374dea9eb3c22de9dc328c0
{"plant_id":1,"bed":"North","height_cm":"282.5","planted_on":"2025-04-20","tags":null}
{"plant_id":2,"bed":"South, by the wall","height_cm":"259.6","planted_on":"2025-02-27","tags":["tags_0vpbvk","tags_0gmhl8"]}
{"plant_id":3,"bed":"North","height_cm":"91.8","planted_on":"2025-10-14","tags":["tags_cljc33"]}
```

Every row holds every column, in declared order. `plant_id` is the contract's primary key, so it is unique and never null; `bed` takes only its allowed values, one of which holds a comma; `height_cm` keeps its precision, scale and range, written as decimal text so no binary float rounds it; `tags` is null with a probability of a tenth per row because the contract does not require it.

## Reproduce a sample

The same contract text, seed, rows, options, as-of day and sample-mode version give the same bytes, on every platform. The as-of day is the day dates and timestamps count back from; leave it out and the sample takes the start of today in UTC and records the day it took. `--json` prints the versioned result document, and its `reproducibility` block holds all of it:

```console
$ fluxsim sample plants.fluid.yaml --rows 3 --seed demo --as-of 2026-01-31 --json > sample.json
$ python3 -c "import json; d = json.load(open('sample.json'))['artifacts']; print(d['reproducibility']['seed'], d['reproducibility']['asOf'], d['sampleModeVersion'], d['ports'][0]['digest'])"
demo 2026-01-31 1 sha256:32bbb16f6c033a885a005ee79487d40a9592d9361374dea9eb3c22de9dc328c0
```

The digest is SHA-256 over the RFC 8785 canonical JSON of the port's rows, so a host can check a stored sample without keeping its rows.

## Sample one port, or leave the input streams out

A contract's ports are its output ports (`exposes[]` with a schema), named by their `exposeId`, and the streams its builds read (`builds[].properties.stream`), named `<build id>/stream`. Name one with `--port`, and leave the streams out with `--no-input-streams`. A port the contract does not have is refused, and the refusal lists the ports it has:

```console
$ fluxsim sample plants.fluid.yaml --port trees  # exit 1
FLX-3411: the contract has no port by that name -- no port 'trees'; the contract's ports are: plants
more: fluxsim explain FLX-3411  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-3411.html
```

An input stream's records carry a key, the value, headers when the stream's metadata reads them, and an illustrative envelope: a partition (the CRC-32 of the key, or of the record's position when the stream has no key), an offset per partition in timestamp order, and a timestamp from the build's event-time column. The result says these are not read from a broker.

## See a contract's policy at work

A port's `policy` says who may read which columns and rows. `--view protected` makes the same rows and shows them the way that policy lets a reader see them, so you can check the policy against rows before anything ships. This contract masks a phone number for every reader, marks `email` as `pii`, lets only `group:finance` read `balance`, and lets that group read only the `plus` rows:

```yaml
# clients.fluid.yaml
fluidVersion: "0.7.7"
kind: DataProduct
id: garden.clients
name: Garden clients
exposes:
  - exposeId: clients
    kind: table
    contract:
      schema:
        - name: client_id
          type: bigint
          required: true
        - name: email
          type: string
          required: true
          sensitivity: pii
        - name: phone
          type: string
          required: true
        - name: plan
          type: "enum('basic', 'plus')"
          required: true
        - name: balance
          type: decimal(8,2)
          required: true
    policy:
      privacy:
        masking:
          - column: phone
            strategy: mask
            params:
              keepLast: 2
      authz:
        columnRestrictions:
          - principal: "group:finance"
            columns: [balance]
            access: allow
        rowFilters:
          - principal: "group:finance"
            where: "plan = 'plus'"
```

The text output starts with a line that names the view and says whether a principal was given, a line that says the hash, token and encrypt values are illustrative, and ends each port's header with the columns it withheld. Without a principal, the view shows the least any reader sees: `balance` is withheld because a restriction names it and no reader is given, `email` is withheld because it is `pii` and nothing treats it, the phone number is masked, and a row is kept only when every row filter selects it:

```console
$ fluxsim sample clients.fluid.yaml --rows 4 --seed demo --as-of 2026-01-31 --view protected
# view protected, no principal
# illustrative: hash, token and encrypt values use keys derived from the seed, not the contract's saltEnv or keyEnv
# output "clients": 3 rows, sha256:08fe1f98a50cd16001aada31ad2851854008f3370a2a440db0bc3d2b2f32e133; withheld ["email", "balance"]
{"client_id":476920,"phone":"**********8w","plan":"plus"}
{"client_id":10007,"phone":"**********ey","plan":"plus"}
{"client_id":388160,"phone":"**********hz","plan":"plus"}
```

Name a principal to see what that reader sees. `group:finance` is allowed `balance`, and its row filter is the only one applied:

```console
$ fluxsim sample clients.fluid.yaml --rows 4 --seed demo --as-of 2026-01-31 --view protected --principal group:finance
# view protected, a principal was given
# illustrative: hash, token and encrypt values use keys derived from the seed, not the contract's saltEnv or keyEnv
# output "clients": 3 rows, sha256:a624de95e4f00622d58a7a73a3409de1c252d90afbeb1b9f9e9de84ac97cb28d; withheld ["email"]
{"client_id":476920,"phone":"**********8w","plan":"plus","balance":"1367.68"}
{"client_id":10007,"phone":"**********ey","plan":"plus","balance":"9135.18"}
{"client_id":388160,"phone":"**********hz","plan":"plus","balance":"4928.72"}
```

The rows are the as-produced rows with the policy applied, not new ones: the same seed gives the same base rows in both views. `--json` adds what changed: each changed column has `"changed": true` and a `change` such as `{"by": "masking", "as": "mask"}` or `{"by": "sensitivity", "as": "withheld"}`, and each port says which row filters it applied. A hash, token or encrypt value is made with keys derived from the seed, never from the contract's `saltEnv` or `keyEnv`, and the result says so. A principal is accepted only with the protected view:

```console
$ fluxsim sample clients.fluid.yaml --principal group:finance  # exit 1
FLX-3419: an option of the sample request is not usable -- principal is accepted only with the protected view
more: fluxsim explain FLX-3419  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-3419.html
```

A policy the view cannot apply is refused before any row is made, with `FLX-3415` naming the port and the rule, instead of showing a view that may be less protected than the contract says. The [sample reference](../reference/sample.md#the-protected-view) lists what is applied, what is refused and what is not modelled.

## Know what is refused

A sample never breaks a declared constraint. What it cannot honour, it refuses before it makes a row, naming the column: a `custom` rule, a regex outside the supported subset, a unique column with fewer possible values than rows. Every bound is published and checked first too:

```console
$ fluxsim sample plants.fluid.yaml --rows 20000  # exit 1
FLX-3414: a sample request is past a published bound -- 20000 rows per port, above the 10000 a sample makes
more: fluxsim explain FLX-3414  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-3414.html
```

`fluxsim describe --self --json` lists the bounds under `sample.bounds`, so a host reads them instead of hard-coding them. The [sample reference](../reference/sample.md) lists every value rule, bound and refusal.

## Call it from a host

A host process calls the same stage without blocking its event loop, and gets the same document the command prints:

```python
import asyncio
from pathlib import Path

from flux_engine import engine

text = Path(workdir, "plants.fluid.yaml").read_text(encoding="utf-8")
result = asyncio.run(engine.sample(text, rows=3, seed="demo", as_of="2026-01-31", deadline=5))
document = engine.envelope(result)
assert document["ok"] and document["artifacts"]["ports"][0]["rows"][0]["plant_id"] == 1
```

`deadline` is seconds, checked between chunks of rows; past it the sample stops with `FLX-3417` and returns nothing partial. The engine cannot stop a thread, so a host that needs a hard limit still enforces it from outside.

## Read next

- [Write a bundle from a profile](./write-a-bundle-from-a-profile.md): when you also hold a profile of the data.
- [Use the FLUID seam](./use-the-fluid-seam.md): change a contract and keep the pinned digest honest.
