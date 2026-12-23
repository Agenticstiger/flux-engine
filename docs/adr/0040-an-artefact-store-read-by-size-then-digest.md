---
title: "ADR 0040: an artefact store read by size, then digest"
---

# ADR 0040: a file too big for a bundle's YAML lives in an artefact store laid out as an OCI image layout, cited by a descriptor, and read by its size and then its digest before any parser sees a byte

## Status

Accepted 2026-11-29. Built with the clique-table type as its first media type: a large clique table is kept in
the bundle's store. The model type, for a generator's model, was built 2026-12-17 (the amendment of that date). Builds on [ADR 0006](./0006-input-digest-is-a-closed-set.md)
(the closed set of inputs), [ADR 0021](./0021-clique-marginals-are-drawn-through-a-junction-tree.md) and
[ADR 0036](./0036-binned-number-columns-join-clique-marginals.md) (clique marginals), and
[ADR 0032](./0032-a-generator-plugin-is-declared-graded-and-stored.md) (a model pinned by its digest). The worker that
is handed a model's bytes is [ADR 0042](./0042-generator-plugins-run-in-a-sandboxed-worker.md)'s.

**Amended 2026-11-29:** a living clone's checkpoints are the one store read from an unbound record and the one
store the engine prunes (see the amendment of that date).

**Amended 2026-12-17:** the status says what is built and what is not.

**Amended 2026-12-22:** a stored clique table is held in memory as its array, no longer as nested decimal texts, and
the cap of its type is 64 MiB (see the last two amendments).

**Built:** the layout, the descriptor, the one reader and the one writer, and five media types: the clique table, the markdown text, the record, the compressed NDJSON that a clone's checkpoints use, and the model of a generator, which the engine reads from a store the command names and hands to the plugin's worker. **Not built:** nothing of this record's own is outstanding.

## Context

**Two kinds of file do not fit in a bundle's YAML.** A clique table written into the Simulation costs about 80 to 110
bytes a cell even after a clique's weight table is cited once, so a profile with a few large cliques reaches the 4 MiB
bound on a bundle file (`MAX_FILE_BYTES` in `flux_engine/seam/resolve.py`) at a few tens of thousands of cells, and the
YAML scanner spends most of `init`'s time reading numbers back. A learned generator's model file is megabytes of
weights that the data owner produces and the bundle pins by `model.digest` (ADR 0032 section 2); it does not belong
in any YAML at all.

**What both need.** One place where the engine reads a file it did not write in this run, and reads it safely: the
bytes are the ones the bundle names, a swapped, truncated or oversized file is refused before it is parsed, and the
read cannot be steered to another file. Today there is no such place. ADR 0006 hashes the YAML documents of a bundle
directory and refuses every other regular file at its top level; it does not descend into subdirectories.

**Borrow before build.** Checked: `flux_engine/safeio.py` (opens with `O_NOFOLLOW`, checks the descriptor after the
open, and refuses links where `O_NOFOLLOW` does not exist), `hashlib`, and the lock file (no content-addressed store).
Read:

- The OCI image specification (Apache-2.0, read on main after v1.1.1). A descriptor is `mediaType`, `digest` and
  `size`. "Before calculating the digest, the size of the content SHOULD be verified to reduce hash collision space";
  `size` exists "so that a client will have an expected size for the content before processing"; retrieved content
  "SHOULD be verified against this digest when consumed via untrusted sources". An image layout is a directory with an
  `oci-layout` file, an `index.json` entry point and a `blobs` directory, and "the content of
  `blobs/<alg>/<encoded>` MUST match the digest". A descriptor may carry `urls` to download from. The specification
  says nothing about links.
- oras-go v3.0.0 (Apache-2.0), `content/oci`: its read-only storage opens the blob's path and returns the file with
  no check of size or digest, leaving verification to the caller (`content.NewVerifyReader`, a reader limited to the
  descriptor's size and teed into a digest verifier); it does not look for links on the read path.
- The huggingface_hub cache (Apache-2.0): blobs named by their hash, with snapshot directories made of links to them.
- The Git object store: objects named by their hash, checked on read by `git fsck` rather than by every reader.

## Decision

### 1. The layout

A store is a directory laid out as an OCI image layout:

- `oci-layout`, holding `{"imageLayoutVersion":"1.0.0"}`;
- `index.json`, an OCI image index whose `manifests` list the descriptor of every blob in the store, sorted by digest;
- `blobs/sha256/`, holding each blob under the 64 lowercase hex digits of its SHA-256, and nothing else.

Only `sha256` is used. The layout lets the standard tools copy a store to and from a registry; the engine itself never
fetches anything, and `index.json` is written for those tools only: the engine never reads it to decide what a blob
is or whether one may be read.

### 2. The descriptor

A blob is cited by a descriptor, `{mediaType, digest, size}`, with optional `annotations` (strings to strings, at most
64 entries of at most 1 KiB each). The engine accepts a descriptor only when:

- `mediaType` is in the store's closed table of media types (section 5);
- `digest` is `sha256:` and 64 lowercase hex digits;
- `size` is a whole number from zero to the media type's cap.

A descriptor with `urls`, `data` or any member the OCI descriptor does not define is refused. These checks come
before the store is touched.

### 3. Where a descriptor comes from, and where a store lives

A descriptor is read only from a document whose bytes are already bound, never from the store itself, from a file
name or from `index.json`. A document is bound when `inputDigest` covers it, when a declaration the bundle pins names
its digest, or when a Merkle head that a reader takes from a channel it trusts binds the digests it holds; a later
record that keeps its own files in a store says which of the three binds them. The uses known now:

| Use | The descriptor | The store |
|---|---|---|
| Data of a bundle, such as clique tables | in the Simulation's YAML, so `inputDigest` covers it | `store/` inside the bundle directory. ADR 0006's selection does not descend, so the store stays outside `inputDigest` by construction; the descriptors that cite it are inside. A pack ships it, since the bundle format walks the directory. |
| A generator's model (ADR 0032) | `model.digest` in the generator's declaration, with the size and media type declared beside it | a directory the person names with `--generator-store`, never a path from a bundle |

A later record that keeps files in a store says where that store lives and which bound document cites its blobs.

### 4. Reading a blob

One function reads a blob, given a store's root and a descriptor, and every reader in the engine goes through it:

1. Check the descriptor (section 2), before any file is opened.
2. Open the root as a directory. Its own path may pass through links the operating system resolves, as `/tmp` does on
   macOS, but it must itself be a directory and not a link.
3. Open `blobs`, then `sha256`, then the blob, each relative to the directory before it, with `O_NOFOLLOW`, and the
   blob with `O_NONBLOCK` as well, so a link anywhere below the root and a FIFO in a blob's place are refused rather
   than followed or waited on. Where the system has no `O_NOFOLLOW`, each name is checked as `safeio` checks it.
4. `fstat` the open blob: it must be a regular file with one link (the store's writer never makes a hard link), and its
   size must equal the descriptor's. A mismatch is refused before a byte is read.
5. Read exactly `size` bytes into memory in bounded chunks, hashing them as they come. A short read, or a byte past
   `size`, is refused. The SHA-256 must equal the descriptor's digest.
6. Only then are the bytes handed on: to the media type's parser, or, for a model, to the sandboxed worker. The bytes
   handed on are the bytes that were hashed. The file is never opened a second time, so it cannot change between the
   check and the use.

A refusal names the store, the descriptor's digest and the check that failed, and never quotes a byte of the blob,
which may hold what a data owner released and nothing more. The refusal codes are registered by the change that
builds the store.

### 5. Media types

The store holds only media types in one closed table in the store module. Each entry names its type, its cap and its
reader. Adding one is a change to that table, which brings its parser and that parser's fuzz test.

| Media type | Cap | Read by | Added by |
|---|---|---|---|
| `application/vnd.agentics.flux.clique-table.v1+npy`: NumPy `.npy` version 1.0, dtype `<i8`, C order | 64 MiB (32 MiB until the second amendment of 2026-12-22) | the engine, which compares the header with the one the bound shape gives and never parses it | the first change that stores clique tables |
| `text/markdown`, UTF-8 | 1 MiB | the engine, as NFC text with no control character but line ends and tabs | the store itself |
| `application/vnd.cncf.model.weight.v1.raw`: one uncompressed weights file | 1 GiB | nobody in the engine: its bytes go to the sandboxed worker only (ADR 0042) | the generator model store (amendment of 2026-12-17) |
| `application/vnd.agentics.flux.record.v1+json` | 16 MiB | the caller that named the descriptor, as bytes it parses with the standard library's `json` under its own bounds | the store itself, for records of later decisions |
| `application/vnd.agentics.flux.ndjson.v1+gzip` | 1 GiB | the caller, which inflates at most the plain size its own bound record states and checks the plain bytes' digest before it parses a line | the store itself, for records of later decisions |

No distribution registers a media type or a reader, and no plugin's code runs in the engine to read a blob: a type
whose bytes only a plugin reads goes to ADR 0042's worker. Every parser in the table imports nothing beyond the engine's core dependencies, the standard library and numpy,
runs no code from the bytes it reads (no `pickle`, no `marshal`, no `torch.load`, no Arrow IPC, no YAML tags), and
refuses anything its format does not define. A media type that is compressed caps its expanded size before it
inflates a byte. A blob is never executed.

### 6. Writing a blob

The writer (`fluxsim init` for a bundle's store, the data owner's tools for a model) computes
the digest and the size from the bytes in memory, then:

1. creates the layout's directories when they are missing, each opened as in section 4;
2. writes the bytes to a new temporary name in `blobs/sha256/`, opened with `O_CREAT | O_EXCL | O_NOFOLLOW` relative
   to that directory, and syncs the file;
3. moves it to its digest's name with `os.replace` inside the same directory, and syncs the directory. When the name is
   already taken, the writer reads the existing blob as section 4 does instead: the same bytes are kept, and different
   bytes under that name are refused as a damaged store;
4. rewrites `index.json` the same way, through a temporary name and `os.replace`, and writes `oci-layout` once, opened
   with `O_CREAT | O_EXCL | O_NOFOLLOW` relative to the root.

Nothing is ever deleted by the engine. A blob that no document cites stays until its owner removes it.

### 7. What a run records

A run records the descriptor of every blob it read in its plan, so its receipt binds them, and `EVIDENCE.md` names
each by its digest: for a model, as "the bytes the engine handed the plugin". The store's layout, its `index.json` and
the path of its root enter no digest. Two stores holding the same blobs give the same run.

### 8. Tests this record asks for

- A swapped blob, a truncated one, one with a byte appended, one with a byte flipped, and one that grows during the
  read: each refused, the size checks before a byte is read.
- A link at the root, at `blobs`, at `sha256` and at the blob; a hard link to a file outside the store; a FIFO and a
  directory in a blob's place: each refused, and nothing outside the root is opened.
- Descriptors: a digest that is short, upper case or not hex; a size above the media type's cap; `urls`; `data`; an
  unknown media type; an unknown member. Each refused before the store is touched, and the descriptor parser fuzzed
  with Hypothesis.
- Each parser in section 5 fuzzed with Hypothesis on every run, and with Atheris on the Linux runner; an import-linter
  contract that the store module and its parsers import neither `pickle` nor `pyarrow` nor `torch`.
- A writer race: two writers of the same blob, a link planted at the temporary name, a damaged blob under the name.
- A bundle whose descriptor changes gets another `inputDigest`; the same blobs in two stores at two paths give the same
  digests.

## Threat model

The four steps of OWASP's Threat Modeling Cheat Sheet (CC BY-SA 4.0): decompose the application, identify and rank
threats with Microsoft's STRIDE categories as prompts, mitigate, then review and validate.

**1. Decompose.** Principals: the bundle's author, who writes the YAML and the descriptors; the store's writer; a
person who names a store on the command line; and someone who can write the store's directory but not the documents
that cite it. Assets: the bytes a run reads, and the files beside the store that a run must never read. Flows: a
descriptor from a bound document to the reader; bytes from the disk through the hash to a parser or to the worker.
Trust boundaries: the bound document against the store's directory, and the reader against the parser.

**2 and 3. Threats and mitigations.**

| # | STRIDE | Threat | Mitigation | Test that checks it |
|---|---|---|---|---|
| A1 | Spoofing | Another file served under a blob's name | the digest of the bytes read must equal the descriptor's | the swapped-blob test |
| A2 | Tampering | A truncated, extended or altered blob, or one that grows while it is read | size from `fstat` against the descriptor before reading; exactly `size` bytes read; the digest after | the truncate, append, flip and grow tests |
| A3 | Tampering | A descriptor changed in the YAML | the YAML is in `inputDigest`, so a changed descriptor is another bundle | the descriptor-change test |
| A4 | Tampering | The file changes between the check and the parse | the parser gets the bytes that were hashed, from one open and one read | a test that replaces the file after the read and shows the parser had the hashed bytes |
| A5 | Information disclosure | A read steered outside the root: `..`, an absolute path, a link, a hard link to a secret | the path is built from checked hex only; every name opened relative to its directory with `O_NOFOLLOW`; one link per blob | the link, hard-link and descriptor tests |
| A6 | Information disclosure | A refusal that prints what a blob holds | refusals name digests and checks only | a blob holding a canary; the canary appears in no message |
| A7 | Denial of service | A huge size, a FIFO, a device, or a compressed bomb | a cap per media type checked before the open; regular files only, opened without blocking; expanded size capped before inflating | the cap, FIFO and directory tests; a bomb test for any compressed type |
| A8 | Elevation of privilege | Code run by a parser: `pickle`, `torch.load`, an Arrow extension type, a YAML tag | a closed table of media types; parsers that run no code; a model's bytes parsed only inside the sandboxed worker | the parser fuzzing; the import-linter contract; an unknown or pickled type refused |
| A9 | Tampering | A writer led by a planted link to overwrite a file outside the store, or a damaged blob kept as good | temporary names opened with `O_EXCL` and `O_NOFOLLOW` in the store's own directory; an existing blob read and checked, never trusted | the writer-race tests |
| A10 | Repudiation | No record of which bytes a run used | every descriptor read goes into the plan and its receipt; `EVIDENCE.md` names each | an evidence test that names the digests of a run's blobs |
| A11 | Information disclosure | A descriptor that makes the engine fetch from the network | `urls` and `data` refused; the engine has no fetch path | the descriptor tests; the offline suite |
| A12 | Elevation of privilege | A distribution's code run in the engine to read a blob | the table is closed; no registration; a plugin's types go to the sandboxed worker | a test that a plugin cannot add a media type or a reader |

What stays outside: a person who can write both a bundle's YAML and its store can make any bundle they like, as they
can today; the store adds no way to read a file that the bundle's own descriptors do not name.

**4. Review and validate.** The change that builds the store maps each row to its test in its description and is
reviewed against this table before it merges; each change that adds a media type adds its parser's rows.

## Consequences

- A clique table or a model leaves the YAML, so the 4 MiB bound applies to the documents a person reads and edits, not
  to the numbers a profile publishes.
- A bundle with a store is a directory with a subdirectory, and it is shipped as one; a bundle without one is
  unchanged, and so is every digest of it.
- Every reader of a file the run did not write goes through one function, so one set of tests covers them all.
- The store can be pushed to and pulled from an OCI registry with the standard tools, as a way to hand a model or a
  clique table over; the engine itself stays offline.

## What would change this decision

- A second hash algorithm: the layout already names the algorithm in the path, and the table of section 2 would gain it.
- A blob too large to hold in memory: the reader would have to hash and parse in one pass over a private copy, since
  a map of a file another process can write is not the file that was hashed. This version refuses such a blob by its
  media type's cap.
- A need to read a store over the network: refused in this version; it would come with its own record.

## Amendment of 2026-11-29: a living clone's checkpoints

[ADR 0043](./0043-a-living-clone-runs-a-world-forward-on-a-clock.md) keeps a living clone's checkpoints in a store at `checkpoints/` in the clone
directory. Two rules of this record change for that store only. Section 3: a checkpoint's descriptors come from the
clone's receipt, which is not bound, and rest on that record's checkpoint trust assumption; checkpoints are the one
exception. [ADR 0044](./0044-a-model-proposes-to-a-clone-the-engine-decides.md)'s outcome store is not one: its index rests on the head. Section 6: the clone prunes
checkpoints older than its last three and genesis, deleting only blobs no kept checkpoint cites; that is the one
deletion the engine makes in a store. For the gzip NDJSON row, the caller is the clone: the checkpoint header cites
the body by a full descriptor and states the plain size and digest beside it, and since that header is not bound, a
stated plain size over 1 GiB is refused before a byte is inflated. The clone adds no row to section 5's table.

## Amendment of 2026-11-30: the clique-table format

The clique-table type is a NumPy `.npy` file, version 1.0, dtype `<i8`, C order. It is NumPy's own format, so standard
tools read the blob without the engine. The engine never parses the header: it renders the header NumPy's writer gives
for the shape the Simulation binds, compares those bytes with the start of the blob, and reads the cells after them,
so a header cannot state a shape, a dtype or an order of its own. The decimal texts of the table are kept as integers
at one scale `10**k`, with `k` at most 18, so the loader restores the same texts and the draws keep their bytes. A
table below 1024 cells stays inline, and so does a table that needs more than 18 places, whose texts are not in their
canonical spelling, or whose blob would pass the type's cap of 32 MiB, which holds just under 4.2 million cells. A
stored table is rebuilt as nested decimal texts of about 100 bytes a cell, so the memory of a load is bounded too: one
load restores at most the cells one blob at the cap holds, counted over every stored form, and a blob cited twice
counts twice. A form past that budget, or whose axes give more cells than the cap holds, header included, is refused
before its blob is read. A load then restores a few hundred megabytes at most, where a cap of 256 MiB would have
allowed more than a gigabyte and a half for one citation alone. In the Simulation the table is the form `{axes, scale,
table}`, where `table` is the blob's descriptor. Rejected: safetensors, whose JSON header is one more thing to parse
for a single array; Arrow IPC and Parquet, which this ADR bars; and keeping the weights in YAML, which outgrows the
bundle file bound.

## Amendment of 2026-12-17: the model type

The model row of section 5 is built, as the first plugin that reads a model needs it.

- **The media type** is `application/vnd.cncf.model.weight.v1.raw`, the name the ModelPack model specification
  (v0.0.7, Apache-2.0) gives one unarchived, uncompressed file of model weights, so the standard tools that copy a store
  to and from a registry name the blob as they name weights. Its cap is 1 GiB. Its reader in the closed table refuses
  (`FLX-3803`): nothing in the engine parses a model, and its bytes go to [ADR 0042](./0042-generator-plugins-run-in-a-sandboxed-worker.md)'s worker only.
- **The descriptor** is the generator's declaration's `model`, with `size` and `mediaType` beside `digest` (ADR 0032
  section 2, amended). The declaration is in the bundle, so `inputDigest` and the expose's `H` bind it. A `model` with
  the digest alone names no blob, and the engine reads none for it.
- **The store** is the directory `--generator-store DIR` names on the command line of `plan`, `run`, `apply` and
  `replay`, never a path from a bundle, a profile or an environment variable. A declared model with no store named is
  refused (`FLX-3128`) before anything is looked up beyond the permission.
- **The read** is section 4's, before any plugin code runs: a model that is missing, truncated, longer or changed by
  one byte refuses the command (`FLX-3801`) with nothing of the plugin imported, naming the expose, the store, the
  digest and the check.
- **What a run records** (section 7): the plan's `generators` entry of the expose holds the model's descriptor as
  `model`, beside `modelDigest`, only when one was read, so every other plan keeps its bytes. `apply`, `replay` and
  `ship` refuse a plan whose `model` differs from the declaration (`FLX-3123`). `EVIDENCE.md` names the model's media
  type, digest and size as the bytes the engine handed the plugin, and never the store's path.
- **What the store holds.** The engine reads a blob by its digest, size and the media type the declaration states, and
  does not read `index.json` to learn what a blob is (section 1). A bundle that names the digest of another blob in the
  store that `--generator-store` names would hand that blob to the plugin, so the person names a store that holds
  models only, as they name a plugin directory that holds the plugins they allow.

## Amendment of 2026-12-22: a stored clique table is held as its array

The amendment of 2026-11-30 says that a stored table is rebuilt as nested decimal texts of about 100 bytes a cell, and
that a load then restores a few hundred megabytes at most. Neither is so any more.

- **The table stays the array its blob holds**, read-only and in the buffer the blob was read into, and a row is spelled
  when a reader takes it ([ADR 0021](./0021-clique-marginals-are-drawn-through-a-junction-tree.md#amendment-of-2026-12-22-a-stored-table-is-held-as-its-array)).
  A load, with the generator's checks, takes about 9 bytes a cell (4,000,000 cells measured), so about 38 MB for the
  4,194,304 cells one load restores. ADR 0021 gives what the later steps of a plan take.
- **One case is still rebuilt as nested texts:** a table with a name that is not in NFC, or that holds a NUL. For it the
  figures of 2026-11-30 stand.
- **The cap and the budget stay**, 32 MiB and the cells one blob at that cap holds, counted as before. They now bound
  the parameter register, which lists every cell at about 500 bytes a cell in plan and validate (100,000 cells
  measured): about 2 GB at the limit, at that rate. The register took the same before this change, and the megabytes
  given on 2026-11-30 left it out.
- The format of the blob, the form in the Simulation and every refusal are as they were.

## Second amendment of 2026-12-22: the cap of a clique table is 64 MiB

The parameter register lists a table of more than 4,194,304 cells as blocks
([ADR 0021](./0021-clique-marginals-are-drawn-through-a-junction-tree.md#second-amendment-of-2026-12-22-the-register-lists-a-large-stored-table-as-blocks)),
so it no longer bounds the type.

- **The cap is 64 MiB**, just under 8.4 million cells, and one load restores at most the 8,388,608 cells a blob at the cap
  holds, counted as before. Of those, the tables the register lists cell by cell take at most 4,194,304 together, the
  total one load held.
- **What bounds it now** is the digests of a run, which spell every cell at 127 to 152 bytes a cell at their peak, and its
  fidelity input, at about 40 bytes a cell on disk (4,198,400 cells measured). An evidence archive holds 256 MiB before
  compression, which a table reaches near 5.5 million cells; `ship` refuses a run past it.
- **A name that is not in NFC, or that holds a NUL**, is refused (`FLX-3105`) in a table of more than 4,194,304 cells. A
  smaller table with one is rebuilt as nested texts, as before.
- The format of the blob and the form in the Simulation are as they were.
