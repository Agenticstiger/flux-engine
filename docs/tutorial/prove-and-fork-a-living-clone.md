---
title: "Prove, fork and replay a living clone"
description: "Show that one day is part of a clone's head without the other days, branch a second clone off at a tick, and rebuild the record from the bundle and the recorded run alone."
---

# Prove, fork and replay a living clone

[The last lesson](./a-living-clone.md) started a clone and checked its record. In this lesson
you do three more things with the clone's **head**, the one fingerprint that stands for every
tick. You show that one day is part of it without handing over the other days. You branch a
second clone off at a tick. And you rebuild the whole record from the bundle and the recorded run, and
see that it gives the same head. Nothing here needs data, an account or a network.

You need the `fluxsim` command from step 1 of [the first tutorial](./first-evidence-pack.md).
Open a new empty directory to work in. One word is new: a **leaf** is the record of one tick: the digest and the row count of
each table, and any entries that took effect. The head is built from the leaves as a [Merkle
root](../reference/glossary.md#merkle-root) is built, and the [glossary](../reference/glossary.md)
has the rest.

## 1. Start a clone and read its head

```console
$ fluxsim clone up --clone-dir library --ticks 8
genesis run ...
clone sha256:...
tick 8, head sha256:...
stopped after 8 ticks: the --ticks count; rows: membership_change=45
```

`clone head` prints the head and says how many leaves it covers. The `tee` keeps a copy in
`head.txt`, so that the next command can read the head from it.

```console
$ fluxsim clone head library | tee head.txt
head sha256:... through tick 8 (9 leaves)
$ HEAD=$(grep -o 'sha256:[0-9a-f]*' head.txt | head -n 1)
```

There are nine leaves for eight ticks. The genesis is leaf 0, and each tick adds one.

## 2. Prove that one day is in the head

A proof is a small file. It holds the leaf of one tick and the hashes along the path from that
leaf up to the head. It holds no row of any tick. Someone who trusts the head can use it to check that the
tick is part of it. The file does tell the reader the clone's id, the tick count the clone
claims, and the digest and row count of the one tick. This writes the proof for tick 2:

```console
$ fluxsim clone prove library --leaf 2 > proof.json
```

Now check it. The check needs only the proof file and a head you trust. It does not need the
clone directory.

```console
$ fluxsim clone prove --check proof.json --head $HEAD
the inclusion proof holds: the leaf of tick 2 is in the tree through tick 8, head sha256:...
head: matched against --head
tick 8: the document's claim; a path does not fix it, and only the clone or a signed head does
```

The last line is a warning. A path of hashes does not fix how many ticks the head covers, so
the "tick 8" is what the proof says, not something it shows. Only the clone, or a head that
someone signed, fixes it.

A proof held against another head fails:

```console
$ fluxsim clone prove --check proof.json --head sha256:0000000000000000000000000000000000000000000000000000000000000000  # exit 1
the proof does not hold: --head: the head the proof reaches, sha256:..., is not the head sha256:0000000000000000000000000000000000000000000000000000000000000000
```

## 3. Fork the clone at tick 5

A fork is a new clone made from the first ticks of another. Here it takes the first five.

```console
$ fluxsim clone fork library --clone-dir fork --at 5 --ttl P7D
clone sha256:..., forked from sha256:...
at tick 5, head sha256:...
in fork, marked to expire at ...; fluxsim clone gc removes it
next: fluxsim clone resume fork   carry it on from tick 5
```

The fork has an id of its own and copies of the five ticks, so its head at tick 5 is the
library's head at tick 5. `--ttl P7D` marks it to expire in seven days. Nothing removes it until you run
`fluxsim clone gc` on its folder.

## 4. Carry the fork on

The library holds eight ticks, and the fork holds five. Carry the fork three days on and
compare. The `grep` prints a line only when the fork's head at tick 8 is the library's head:

```console
$ fluxsim clone resume fork --ticks 3 | grep "tick 8, head $HEAD"
tick 8, head sha256:...
```

The fork wrote ticks 6 to 8 by itself, and they came out the same as the library's. Each draw
belongs to an entity and a version, not to a clone, so two clones of one world that have the
same tick length and no entries, and run the same days, reach the same head.

## 5. Rebuild the record from the bundle and the run

`clone up` also wrote the demo world's bundle to `.flux/demo-world` and kept the genesis run
under `.flux/runs`. A replay needs only those two and the head to hold the result against. It runs the eight
ticks again, without the clone directory, and refuses a head that differs. If the clone used
another tick length, or has entries, add `--tick` and `--entries`.

```console
$ RUN=$(ls .flux/runs)
$ fluxsim clone replay .flux/demo-world --run-id $RUN --through 8 --assert-head $HEAD
replay through tick 8 matches asserted head sha256:...
```

So someone who has the bundle, the recorded run and the head you published can check that
the head is the one they give, without the clone directory. That is what the head is for. To
check the clone's own files, run `fluxsim clone verify` on it.

## Read next

- [Time: lifetimes, versions, rates and clones](../explanation/time-in-a-run.md): how the
  clock works, what a clone does by itself and what it does not do.
- [Determinism and the seed tree](../explanation/determinism-and-the-seed-tree.md): why a value
  depends on its path and not on the order of the draws, which is what lets two clones agree.
- [Export a clone and clear away old forks](../how-to/export-a-clone-and-clear-away-forks.md): write a clone as a run, and collect the forks that have expired.
