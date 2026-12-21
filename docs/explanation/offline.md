---
title: "Runs offline: your data and your model stay yours"
description: "FLUX needs no internet to produce results and has no LLM inside it. Where the network can be touched, how to keep it off, how an object store target treats instance metadata, and how CI checks it."
---

# Runs offline: your data and your model stay yours

FLUX is built for people who care where their data goes and which model reads it. This page says what the engine promises, every place the network can be touched, how to keep each one off, and how the project checks the promise.

## The promise

- FLUX needs no internet to produce results. `init`, `validate`, `plan`, `apply`, `run`, `verify`, `ship`, `replay`, `story`, `calibrate`, `forecast`, `explain`, `describe` and `plugins` are all local.
- No socket, HTTP client or LLM library is used outside tests, other than the places listed in the next section. Schema validation never fetches a remote reference.
- There is no telemetry and no update check.
- There is no LLM inside FLUX. Any AI help uses the model you choose, for example the one in your IDE. The [agent skills](https://github.com/Agenticstiger/flux-engine/blob/main/skills/README.md) are plain text that runs on that model, a local one included.
- Consumer queries (the `sql` extra) run DuckDB in a child process with external access, extension install and load, and community extensions all off, and its configuration locked.

## Every place the network can be touched

| Where | When | How to keep it off |
|---|---|---|
| A `--sink` to an object store: `s3://`, `gs://`, `az://` or `abfs://`, with the `parquet`, `arrow-ipc` or `delta` sink | Only when you name such a target | Write to a local directory instead, for example `--sink parquet:./out` |
| A `--sink adbc:...` database target | Only when you name a driver and a database that is not local | Use a local file such as `adbc:sqlite` or `adbc:duckdb`, or no database sink |
| An Iceberg catalogue, `--sink iceberg:...` | Only when your own pyiceberg configuration points it at a remote catalogue | Do not pass the `iceberg` sink, or configure a local catalogue |
| A Kafka sink, `--sink kafka:HOST:PORT[,...]` | Only when you name it: it contacts the brokers you name, if you name one the schema registry (`--sink-opt registry=URL`), and with `sasl-mechanism=OAUTHBEARER` the token endpoint `oauth-endpoint` names. With a proxy set in the environment (`HTTPS_PROXY`, `ALL_PROXY`), the token endpoint and the registry are reached through it: TLS stays end to end, but the proxy sees the host names. With a credential over `SASL_PLAINTEXT` it also resolves the brokers' names, to check that each is this machine | Do not pass the `kafka` sink, or name brokers, a registry and a token endpoint on this machine |
| A living clone's Kafka target, `clone up --to kafka:HOST:PORT` | Only when you name it: it contacts the brokers you name | Do not pass `--to kafka:`, or name a broker on this machine |
| `clone up --local` | Only when you pass it: it talks to your local Docker daemon, and pulls the Kafka image from its registry when the image is not on the machine (the pull is one of the commands shown before you agree) | Do not pass `--local`, or pull the image first: `docker pull` the digest the confirmation shows |
| `OpenLineageHttpEmitter` (the `lineage` extra) | Only when your own code builds it with a URL | Do not build it with a URL |

Nothing else touches the network. To be sure for a whole session, run FLUX where there is no network: `unshare --net` on Linux, or `docker run --network none`.

## Object stores and instance metadata

A cloud credential chain can end by asking the cloud's instance metadata service (`169.254.169.254` and its siblings) for the credentials of the machine it runs on. FLUX does not let that happen by surprise.

An S3, GCS or Azure target with no explicit credentials is refused before the run with `FLX-3505`. Nothing is contacted. The refusal is the same for the `parquet`, `arrow-ipc` and `delta` sinks.

Explicit credentials are the ones the store reads from your environment:

| Target | Counts as explicit credentials |
|---|---|
| `s3://` | `AWS_ACCESS_KEY_ID` with `AWS_SECRET_ACCESS_KEY`; or `AWS_WEB_IDENTITY_TOKEN_FILE` with `AWS_ROLE_ARN`; or `AWS_SKIP_SIGNATURE=true` for a public bucket |
| `gs://` | `GOOGLE_SERVICE_ACCOUNT`, `GOOGLE_SERVICE_ACCOUNT_PATH`, `GOOGLE_SERVICE_ACCOUNT_KEY`, `GOOGLE_APPLICATION_CREDENTIALS`, `GOOGLE_BEARER_TOKEN` or `GOOGLE_SKIP_SIGNATURE`; or the gcloud application default credentials file, `~/.config/gcloud/application_default_credentials.json` |
| `az://` and `abfs://` | An account key (`AZURE_STORAGE_ACCOUNT_KEY`), a SAS (`AZURE_STORAGE_SAS_KEY`) or `AZURE_STORAGE_TOKEN`; or a client id with a client secret and a tenant; or a client id with a tenant and `AZURE_FEDERATED_TOKEN_FILE`; or `AZURE_USE_AZURE_CLI=true`; or `AZURE_SKIP_SIGNATURE=true` |

Some cases to know:

- An AWS profile alone does not count for the `parquet` and `arrow-ipc` sinks, because the store does not read profiles. It counts for the `delta` sink.
- The container credential URIs of ECS and EKS count as instance identity, so they need the opt-in below.
- A sink takes no credential as an option (`FLX-3508`).

If you mean to use the credentials of the machine or workload itself (an EC2, ECS or pod role, an Azure managed identity, a GCE service account), say so with the opt-in:

```text
fluxsim run . --sink parquet:s3://my-bucket/simulations/run-a --sink-opt instance-identity=true
```

`instance-identity` is a true or false option, like `verify`. The `parquet`, `arrow-ipc` and `delta` sinks accept it. With it, the run behaves as it did before this rule. Without it and without explicit credentials, `fluxsim explain FLX-3505` prints the cause and the remedy: set explicit credentials in your environment, or pass the opt-in.

The `adbc` sink and Iceberg catalogues are configured by your own settings and are unchanged by this rule: FLUX hands the database driver and the catalogue loader only what you configured, and neither offers one setting that stops a client from asking a metadata service, so the rule does not cover them. To control what they contact, set it where they read their own configuration: the driver options of the `adbc` sink (`--sink-opt db.KEY=VALUE`), and the catalogue's configuration for `iceberg` (the `.pyiceberg.yaml` in your home directory or the `PYICEBERG_*` variables).

## Plugins

A generator plugin, declared in a bundle, is your own code. It runs in a worker process of its own, never in the engine's process, under the platform's deny-default sandbox: Seatbelt on macOS, and on Linux bubblewrap or Landlock with seccomp. The worker has no network, no process of its own beyond the worker, no file it may write, and no file it may read beyond the interpreter, its installed packages, the engine's package and the plugin's own directory, which is read-only to it. When the bundle declares the plugin's model by its digest, size and media type, FLUX reads the model from the artefact store you name with `--generator-store DIR`, by its size and then its digest, before any plugin code runs, and hands the worker the bytes: the plugin takes them with its `load_model(data)` method and never opens the store; name a store that holds models only, since a bundle can name any blob in it by its digest. Where no sandbox can be applied (Windows, or a machine where every probe fails) the command is refused (`FLX-3126`), unless you add `--generator-sandbox none` to your own command, which runs the worker unconfined with your privileges; the plan and `EVIDENCE.md` record how each plugin ran. A plugin is imported only when you allow it by name with `--allow-generator NAME`, and `FLX-3119` is the refusal when you have not. It is found only in a plugin directory you name on the command line: install it there with `pip install --only-binary :all: --target DIR <plugin>` and pass `--generator-path DIR`. The directory is never on the engine's `sys.path` and never a site directory, so no `.pth` file in it runs. Only the declared plugin and its declared dependencies can be imported from it, by any import in the worker; a dependency that duplicates an installed module is imported from the environment. A plugin that provides a name FLUX can already import is refused, and so is a dependency whose name is a standard-library module or one that FLUX imports and the environment lacks. When a dependency is one that FLUX has as an optional extra, such as `pyarrow`, install the plugin with `--no-deps` and its own dependencies only. A plugin installed in the environment that runs FLUX is refused (`FLX-3117`), because its `.pth` files would run in every interpreter of that environment, and so is a plugin directory that is on `sys.path` or is a site directory, or whose `RECORD` files list a `.pth` file, a `sitecustomize` or `usercustomize` module, or a path that leaves the directory.

So allow only plugins you trust, and run a bundle you did not write in a container with no network.

## AI help

There is no LLM inside FLUX, and the engine never sends a prompt or a row to a model. The [agent skills](https://github.com/Agenticstiger/flux-engine/blob/main/skills/README.md) in the `skills/` directory are plain text. Your agent reads them and runs the `fluxsim` commands on whichever model you chose, a local one included. They pre-approve nothing, so the agent asks before each command.

## How it is checked

Three checks run in CI:

1. Every pytest run CI makes blocks sockets except loopback and Unix sockets (the pytest-socket flags `--disable-socket --allow-hosts=127.0.0.1,::1,localhost --allow-unix-socket`). A connection to any other host fails. A test may opt out only with a reviewed entry, and none does today.
2. A CI job named "Offline journey" runs a real command line journey inside `sudo unshare --net`, with only loopback up: `fluxsim init` from a contract and a profile, `plan`, `run --verify --ship`, `story`, and a consumer query check. Every command must exit 0.
3. `tests/test_offline_guard.py` scans the source. No module imports a network or model client outside the reviewed places: the sinks and the OpenLineage emitter.

To run them yourself:

```text
make test-fast
scripts/offline_journey.sh
sudo unshare --net scripts/offline_journey.sh
```

`make test-fast` runs with the socket flags. `scripts/offline_journey.sh` runs the journey on any machine, and the last line runs it with no network on Linux.

## Limits

- The socket block covers the test process. The namespace job covers subprocesses and the whole program.
- The plugin flags block connections, not DNS lookups.
- A hostile plugin, or a library you install yourself, is outside what FLUX can promise.
- A plugin run with `--generator-sandbox none` is unconfined, and a sandbox is not a promise about a plugin you have not reviewed. See above.

See also [the evidence pack, and what it does not claim](./the-evidence-pack.md) and [load a simulation into a database](../how-to/load-a-simulation-into-a-database.md).

## Read next

- [Load a simulation into a database](../how-to/load-a-simulation-into-a-database.md): write rows to files, a database or an object store.
- [Stream a simulation into Kafka](../how-to/stream-a-simulation-into-kafka.md): send a run's streams to Kafka topics.
- [The evidence pack, and what it does not claim](./the-evidence-pack.md): what a pack holds, and what a recipient can check offline.
