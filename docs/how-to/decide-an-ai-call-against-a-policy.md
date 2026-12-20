---
title: "Decide an AI call against a policy"
description: "Ask the enforcement gate whether one AI call is allowed under a policy, read the reason it gives, and run the specification's test cases for the gate."
---

# Decide an AI call against a policy

Use this page when you want to know, before any model runs, whether the engine would let an AI call go ahead. The engine asks one place, the enforcement gate. The gate follows RFC-04, the FLUX specification's rules for AI calls. [What RFC-04 and the gate are](../explanation/architecture.md#words-this-page-uses) says more. You need no bundle here: the command reads one file and writes nothing.

## Write the request

A request file holds two objects. The `policy` says what is allowed: which models, which use cases and how many tokens. The `request` describes one call: the model, the use case, the purpose and the number of tokens.

```console
$ cat > request.json <<'EOF'
{
  "policy": {
    "allowedModels": ["small-local-model"],
    "tokenBudget": 5000,
    "allowedUseCases": ["summarize_tickets"],
    "deniedUseCases": ["advertising"],
    "purposeLimitation": true
  },
  "request": {
    "model": "small-local-model",
    "useCase": "summarize_tickets",
    "purpose": "summarize support tickets for the team",
    "tokens": 1200
  }
}
EOF
```

## Decide it

```console
$ fluxsim gate decide --request request.json
{
  "allow": true,
  "effectiveBudget": 5000,
  "policyDigest": "sha256:...",
  "reason": "the call satisfies every constraint of the policy",
  "reasonCode": "ALLOWED",
  "request": {
    "model": "small-local-model",
    "purpose": "summarize support tickets for the team",
    "tokens": 1200,
    "useCase": "summarize_tickets"
  }
}
```

The command exits with 0, which means the call is allowed. `reasonCode` is a fixed word that a program can test, and `reason` says the same in a sentence. `policyDigest` is a fingerprint of the policy, so a record of a decision can be tied back to the policy that made it.

## Read a refusal

Ask for more tokens than the policy gives. The `sed` command writes a second request file with 9000 tokens:

```console
$ sed 's/"tokens": 1200/"tokens": 9000/' request.json > too-many.json
$ fluxsim gate decide --request too-many.json   # exit 3
{
  "allow": false,
  "effectiveBudget": 5000,
  "policyDigest": "sha256:...",
  "reason": "requested 9000 tokens, effective budget is 5000",
  "reasonCode": "TOKEN_BUDGET_EXCEEDED",
...
```

A refusal exits with 3. The call was decided, and the answer is no. Here is a use case that the policy lists as denied:

```console
$ sed 's/"useCase": "summarize_tickets"/"useCase": "advertising"/' request.json > denied.json
$ fluxsim gate decide --request denied.json | grep reasonCode   # exit 3
  "reasonCode": "USE_CASE_DENIED",
```

The gate runs its checks in a fixed order, and the first check that fails gives the reason. A use case that is on the denied list is refused even if the allowed list names it too.

| Reason code | What the gate found |
|---|---|
| `INVALID_POLICY` | The policy is not valid, for example it has no token budget. The gate refuses every call under it. |
| `INVALID_REQUEST` | The request is malformed. |
| `MODEL_NOT_ALLOWED` | The model is not in `allowedModels`. |
| `USE_CASE_DENIED` | The use case is in `deniedUseCases`. |
| `USE_CASE_NOT_ALLOWED` | The policy has an `allowedUseCases` list, and the use case is not on it. |
| `PURPOSE_REQUIRED` | `purposeLimitation` is on, which is the default, and the request gives no purpose, or a blank one. |
| `TOKEN_BUDGET_EXCEEDED` | The request asks for more tokens than the budget. |
| `WINDOW_BUDGET_EXCEEDED` | A request that carries a `window` has already spent so many tokens in it that this call takes the total over the policy's budget. |

## A request that cannot be decided

Exit code 3 is a decision. A file that the gate cannot read as a request is not decided at all, and the command exits with 1:

```console
$ echo '{"policy": {}}' > broken.json
$ fluxsim gate decide --request broken.json   # exit 1
the gate request broken.json: missing required field 'request'
```

A script can tell the two apart: 3 means refused, and 1 means that the question was never answered.

## Use it in a script

With `--json`, the answer is the usual envelope, and the decision is in `artifacts`:

```console
$ fluxsim gate decide --request request.json --json | python3 -c "import json, sys; print(json.load(sys.stdin)['artifacts']['reasonCode'])"
ALLOWED
```

A shell can also read the exit code alone:

```console
$ if fluxsim gate decide --request too-many.json > /dev/null; then echo allowed; else echo "not allowed, exit $?"; fi
not allowed, exit 3
```

## Check the gate against the specification

The specification publishes test cases for the gate, the RFC-04 vectors. Each one holds a policy, a request and the decision the gate must give. `fluxsim gate conform` runs every one against this engine and reports how many passed:

```console
$ fluxsim gate conform
... RFC-04 conformance vectors passed
```

The command exits with 1 if any vector fails. `fluxsim verify` replays the same cases as one of its checks ([why verify has five legs](../explanation/the-six-step-loop.md#why-verify-has-five-legs)). To run your own file of vectors, pass `--vectors FILE`.

## Read next

- [The six-step loop](../explanation/the-six-step-loop.md): how `verify` replays these test cases, and the table of exit codes.
- [Architecture](../explanation/architecture.md#words-this-page-uses): what RFC-04 and the gate are.
- [`fluxsim gate`](../reference/cli/gate.md): every option of both commands.
