---
title: "See which names a rule can use"
description: "Print the names that an expression may read in a bundle, with their types, and use them to fix a condition that the plan refuses."
---

# See which names a rule can use

Use this page when you write a condition in a bundle, such as the condition that starts a journey, and you need to know which names it may read. An expression may read only the names in the bundle's attribute model, and `fluxsim plan` refuses any other name. `fluxsim expr model` prints that model for your bundle. It reads the bundle and writes nothing.

Start from the bundle that `fluxsim init` writes:

```console
$ fluxsim init demo
created demo with a small FLUX bundle and its FLUID contract (10 files):
...
$ cd demo
```

## Print the model

```console
$ fluxsim expr model --bundle . | python3 -c "import json, sys; print(list(json.load(sys.stdin)['scopes']))"
['event', 'observed', 'subject']
```

The model is one JSON document with three scopes. Each scope is a place where an expression can sit:

- `event` is for a condition on a signal: a journey's trigger condition and a detector's predicate. The names are the fields of the event and the payload of the signal.
- `subject` is for a condition on one customer: a segment's query and a journey's guards. The names include the persona, the lifecycle state, the market and the traits that the personas declare.
- `observed` is for a playback's persona mapping. It holds aggregate measures of observed customers, never raw records.

Each scope has `paths`, which give the type of every full name, and `aliases`, which map a short name to its full name. The `event` scope has one pair of them for each signal. Here are the names of the demo's one signal:

```console
$ fluxsim expr model --bundle . | python3 -c "import json, sys; m = json.load(sys.stdin); print(m['scopes']['event']['sig-payment-aborted']['aliases'])"
{'amount': 'data.amount', 'attempts': 'data.attempts', 'channel': 'data.channel'}
$ fluxsim expr model --bundle . | python3 -c "import json, sys; m = json.load(sys.stdin); print(m['scopes']['event']['sig-payment-aborted']['paths']['data.attempts'])"
{'type': 'number'}
```

The journey in this bundle starts when `attempts >= 2`. The name `attempts` is the short form of `data.attempts`, which is a number, so the comparison is allowed. A name of the `enum` type lists its levels, which are the values a condition can compare it with:

```console
$ fluxsim expr model --bundle . | python3 -c "import json, sys; m = json.load(sys.stdin); print(m['scopes']['subject']['paths']['subject.lifecycle'])"
{'levels': ['active', 'atrisk', 'churned', 'new'], 'type': 'enum'}
```

The model depends on your bundle. It lists the personas that the Simulation names, the lifecycle states of its world and the payload of each signal. A bundle with more than one Simulation needs `--simulation-id` to say which one to read.

## Use a name that is not in the model

Change the journey's condition to a name that no signal carries:

```console
$ sed -i.bak 's/condition: "attempts >= 2"/condition: "retries >= 2"/' journey.flux.yml
$ rm journey.flux.yml.bak
$ fluxsim validate .
.: valid -- 9 FLUX document(s), 1 FLUID contract(s), 1 Simulation(s)
$ fluxsim plan .   # exit 1
FLX-6004: 'retries' is not an attribute of the event scope
more: fluxsim explain FLX-6004  https://agenticstiger.github.io/flux/engine/reference/errors/FLX-6004.html
```

The check that finds the mistake is `plan`: `validate` still passes. The message names the name and the scope. Look the name up in the model, pick the one you meant, and plan again:

```console
$ sed -i.bak 's/condition: "retries >= 2"/condition: "attempts >= 2"/' journey.flux.yml
$ rm journey.flux.yml.bak
$ fluxsim plan .
plan written to ...
...
```

## Read next

- [Add a journey](./add-a-journey.md): write a signal, a detector and a journey, and fix the mistakes that stop it.
- [Model your customers](./model-customers.md): write a segment's query over the subject scope.
- [The expression language](../spec/EXPR-SPEC.md): the grammar, and the attribute model in full.
