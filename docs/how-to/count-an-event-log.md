---
title: "Count an event log"
description: "Write the directly-follows counts of an object-centric event log as one document that may leave the owner's side, with a minimum count and no record in it."
---

# Count an event log

Use this page when you hold an event log and must send out what it says about the order of steps, without sending any of the log. `fluxsim boundary count` reads the log where it is and writes one small document of counts. The document holds no id, no time and no attribute of the log.

An event log is records, so it stays with you. What may leave is a count: how often one step comes straight after another on the same object. You choose the steps in a short declaration file. Only those steps are counted.

## Write a log and a declaration

The log is an OCEL 2.0 JSON file. This one is a library's loans. Six loans are requested and approved, and five are returned.

```console
$ cat > loans.ocel.json <<'EOF'
{
  "objectTypes": [{"name": "loan"}],
  "eventTypes": [{"name": "request"}, {"name": "approve"}, {"name": "return"}],
  "objects": [
    {"id": "loan-1", "type": "loan"}, {"id": "loan-2", "type": "loan"}, {"id": "loan-3", "type": "loan"},
    {"id": "loan-4", "type": "loan"}, {"id": "loan-5", "type": "loan"}, {"id": "loan-6", "type": "loan"}
  ],
  "events": [
    {"id": "event-1", "type": "request", "time": "2026-01-01T10:00:00Z",
     "relationships": [{"objectId": "loan-1"}, {"objectId": "loan-2"}, {"objectId": "loan-3"},
                       {"objectId": "loan-4"}, {"objectId": "loan-5"}, {"objectId": "loan-6"}]},
    {"id": "event-2", "type": "approve", "time": "2026-01-02T10:00:00Z",
     "relationships": [{"objectId": "loan-1"}, {"objectId": "loan-2"}, {"objectId": "loan-3"},
                       {"objectId": "loan-4"}, {"objectId": "loan-5"}, {"objectId": "loan-6"}]},
    {"id": "event-3", "type": "return", "time": "2026-01-09T10:00:00Z",
     "relationships": [{"objectId": "loan-1"}, {"objectId": "loan-2"}, {"objectId": "loan-3"},
                       {"objectId": "loan-4"}, {"objectId": "loan-5"}]}
  ]
}
EOF
```

The declaration names each object type and the pairs of steps to count. It holds text only. A number in it is refused.

```console
$ cat > loans.declaration.json <<'EOF'
{
  "_schemaURL": "https://agenticstiger.github.io/flux/engine/spec/event-log-declaration/1-0-0/FluxEventLogDeclaration.json",
  "objectTypes": [
    {
      "name": "loan",
      "edges": [
        {"from": "request", "to": "approve"},
        {"from": "approve", "to": "return"},
        {"from": "return", "to": "request"}
      ]
    }
  ]
}
EOF
```

## Write the counts

Give the log as a `file://` URL, the declaration as a path, and a new name for the document.

```console
$ fluxsim boundary count --event-log file://$PWD/loans.ocel.json --declare loans.declaration.json -o loans.counts.json
wrote loans.counts.json
3 directly-follows counts over 1 object types, minimum count 5
declaration sha256:...
$ cat loans.counts.json
{
  "_producer": "https://github.com/Agenticstiger/flux-engine",
  "_schemaURL": "https://agenticstiger.github.io/flux/engine/spec/boundary-counts/1-0-0/FluxBoundaryCounts.json",
  "counts": {
    "declaration": {
      "digest": "sha256:..."
    },
    "directlyFollows": [
      {
        "count": 5,
        "from": "approve",
        "objectType": "loan",
        "to": "return"
      },
      {
        "count": 6,
        "from": "request",
        "objectType": "loan",
        "to": "approve"
      },
      {
        "count": 0,
        "from": "return",
        "objectType": "loan",
        "to": "request"
      }
    ],
    "minCount": 5
  }
}
```

Every step you declared is in the document, in order. A step that nothing followed has a count of zero. The command made no state directory and kept nothing.

The `declaration` digest says which question the counts answer. The same question gives the same digest, whatever the order or the spelling of the file.

## Keep small counts out

A step that few objects took can say something about them. The command has a floor, `--min-count`, and it is 5 unless you set it. It counts the objects that took the step, not the times it was taken, so one loan that went round again and again does not make a safe count. The floor counts the objects of the type you declared, so declare the type that is the unit to protect: one borrower with five loans is five loans. A count above the floor can still be made mostly by one object. An edge that from 1 up to one below the floor of objects took refuses the whole document, and nothing is written. An edge no object took passes.

A second log holds only three loans.

```console
$ cat > small.ocel.json <<'EOF'
{
  "objectTypes": [{"name": "loan"}],
  "eventTypes": [{"name": "request"}, {"name": "approve"}, {"name": "return"}],
  "objects": [{"id": "copy-1", "type": "loan"}, {"id": "copy-2", "type": "loan"}, {"id": "copy-3", "type": "loan"}],
  "events": [
    {"id": "event-x1", "type": "request", "time": "2026-02-01T10:00:00Z",
     "relationships": [{"objectId": "copy-1"}, {"objectId": "copy-2"}, {"objectId": "copy-3"}]},
    {"id": "event-x2", "type": "approve", "time": "2026-02-02T10:00:00Z",
     "relationships": [{"objectId": "copy-1"}, {"objectId": "copy-2"}, {"objectId": "copy-3"}]}
  ]
}
EOF
$ fluxsim boundary count --event-log file://$PWD/small.ocel.json --declare loans.declaration.json -o small.counts.json   # exit 1
FLX-5044: a boundary document cannot be written or read -- the counts hold 1 edge that fewer than 5 objects took, and nothing was written: object type 'loan', from 'request' to 'approve'. ...
more: fluxsim explain FLX-5044  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-5044.html
```

The message names the edge and never a count. Keep it to yourself: it says which edge is small. Drop the edge from the declaration. A document written again without it shows, to anyone who knows your question, that the edge was small. Or lower the floor with `--min-count`, down to 1, if you accept what an edge that few objects took says. The document records the floor it was written under, so a reader knows what it promises.

Know what the floor does not do. It looks at one document. A reader who holds two documents over logs that overlap can subtract one from the other. Choose what you send with that in mind.

## What a refusal looks like

The document is written to a new name only. A name that exists, a link and a directory are refused and left as they were.

```console
$ fluxsim boundary count --event-log file://$PWD/loans.ocel.json --declare loans.declaration.json -o loans.counts.json   # exit 1
FLX-5044: a boundary document cannot be written or read -- the output loans.counts.json is taken, and the document is written to a new name only
more: fluxsim explain FLX-5044  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-5044.html
```

A declaration that is wrong is refused with [FLX-5045](../reference/errors/FLX-5045.md), and the message names the place in the file. A log that is wrong is refused with [FLX-5043](../reference/errors/FLX-5043.md).

A log over 16 MiB is refused too. Give `--max-log-bytes` the number of bytes to allow, and run it on a machine with memory to spare: a parsed log can take up to about fifty times the size of its file.

```console
$ fluxsim boundary count --event-log file://$PWD/loans.ocel.json --declare loans.declaration.json -o more.counts.json --max-log-bytes 67108864
wrote more.counts.json
3 directly-follows counts over 1 object types, minimum count 5
declaration sha256:...
```

[The size of the log](../reference/boundary-counts.md#the-size-of-the-log) lists the bounds that stay.

## Read next

- [The boundary counts document](../reference/boundary-counts.md): every member, the declaration format, the exit codes and the error codes.
- [Ship with evidence](./ship-with-evidence.md): write what leaves a table, and pass the fidelity gate with a slice.
