# FLUX Simulation Engine: kernel v2 normative specification (v0.2)

> **In short.** Kernel `0.2.0` and the seed tree `flux-seed/2` are the second version of the rules that make a run repeat exactly. A new plan takes kernel `0.2.0` by default from engine 0.9.0, and kernel `0.1.0` stays selectable and gives the same digests for plans that name it. This page states only what `0.2.0` changes.

Status: normative for kernel `0.2.0` and seed tree `flux-seed/2`, decided in
[ADR 0010](../adr/0010-faster-generation-through-a-second-kernel.md). The engine implements it beside kernel `0.1.0`,
and from 0.9.0 it is the kernel a new plan takes when `fluxsim plan` is given no `--kernel`.
Kernel `0.1.0` stays specified by [KERNEL-SPEC.md](./KERNEL-SPEC.md) and stays selectable (`fluxsim plan --kernel 0.1.0`):
a plan or an evidence pack that names `0.1.0` runs under it, to the same digests.

This document states what kernel `0.2.0` changes. Every rule of KERNEL-SPEC.md that it does not replace holds for
`0.2.0` as written; "KERNEL-SPEC §n" below means that document's section. Two vector files pin every rule here:
`tests/vectors/kernel2-streams-vectors.json` (the integer side) and `tests/vectors/kernel2-transforms-vectors.json`
(the binary64 side). `tests/kernel2/reference.py` computes them, and `python -m tests.kernel2.test_kernel2_vectors`
regenerates them. An implementation is held to the vector files, not to the reference.

What v2 changes, in one paragraph: a stream is no longer a numpy generator built per path. It is Philox4x64-10, a
pure function of a key and a counter: the key comes from the path with its ordinals left out, and the counter holds
the ordinals, the draw's index and an attempt. So the words of every row of a column come from one call, and any row
from any process. Continuous draws are binary64 arithmetic in a fixed order instead of `decimal`, and keys and
generated identifiers come from Philox instead of a sha256 per value. Integer rules that v1 already states exactly
(`bernoulli`, `categorical`, the LRM) are unchanged, applied to v2's words, and `poisson` keeps v1's cumulative sums.

---

## 1. Versions

| Name | Kernel `0.1.0` | Kernel `0.2.0` |
|---|---|---|
| `kernelVersion` | `0.1.0` | `0.2.0` |
| `seedTreeVersion` | `flux-seed/1` | `flux-seed/2` |
| `traceVersion`, `runFormatVersion` | unchanged | unchanged |

`kernelVersion` is in `inputDigest` (KERNEL-SPEC §11), so a plan is bound to its kernel. A new plan picks its kernel
with `fluxsim plan --kernel` and takes `0.2.0` when it names none, and every stage runs and stamps the kernel of the
plan it reads, never the default (KERNEL-SPEC §1).

## 2. The root, a path's key and a draw's counter (replaces the derivation in KERNEL-SPEC §3)

The canonical path table of KERNEL-SPEC §3, the generator's cell path (SEAM-FIDELITY-SPEC section 1), the rule that
a stream is addressed by its path and never by spawn order, `seed-paths.ndjson` and `seedTreeDigest` all hold. A path
is materialised when any block of it is read.

```text
root_label    = b"flux-seed/2" + NUL + H_bytes + NUL + effective_seed.to_bytes(8, "big", signed=True)
root          = sha256(root_label)
key_label     = label(path) of KERNEL-SPEC §3, with every ordinal part replaced by the empty string
key(path)     = sha256(b"flux-seed/2" + NUL + root + NUL + key_label)[0:16]
              = (k0, k1), bytes 0..7 and 8..15, each big-endian
counter(path, draw, attempt) = (o1, o2, draw, attempt)
block         = Philox4x64-10(counter, key) = (w0, w1, w2, w3)
```

- **Ordinal parts** are the parts the path's shape marks as ordinals: the subject ordinal, an occurrence, a step, a
  call ordinal, a run index, a row, an entity index, a version index (section 8.4). `o1` and `o2` are the path's ordinals in order, `0` where it has fewer than two;
  no canonical shape has more. An ordinal, a draw index or an attempt that does not fit in 64 bits is refused
  (`FLX-2202`).
- **One key per shape and names.** No name part is empty, and an empty part marks an ordinal, so a key label tells
  where its ordinals were. The canonical shapes differ from each other in their length or in a literal part, so two
  paths share a key label only when they have the same shape and the same names, and then their counters differ in
  their ordinals. A shape added to the table must keep that property; `tests/kernel2` checks it for every shape.
- **Draw indices.** Each call a consumer makes to a sampler of section 4 or 5 (`uniform53`, `bernoulli`,
  `categorical`, `bounded`, `truncated_normal`, `exponential`, `poisson`) takes the next index of its path,
  `0, 1, 2, ...`, in the order kernel `0.1.0`'s consumer makes those calls; never one index per word. A `permutation`
  of `n` takes `n - 1` indices, from `first`, the number of calls made on the path before it. The index a draw takes
  never depends on a value drawn before it: a generator cell's value draw keeps its index whether or not the cell is
  null. For example, a generator cell makes its null draw first when its column declares a `nullFraction`, then its
  value, and a histogram value is a `categorical` draw then a `bounded` one (`generator/rows.py`). A signal's first
  occurrence draws its count, then its start offset when the window is longer than zero, then its payload fields in
  NFC order; each later occurrence draws its gap, then its payload (`runtime/signals.py`). The consumers' code is
  where that order is written; kernel `0.2.0` keeps it.
- **Dependency paths.** The path of a contract dependency's draw (EXPR-SPEC-2 section 8), `("sim", sim_id,
  "dependency", R, "key", K, column)`, has no ordinal part, so its key is the whole path and its counter's two
  ordinals are zero; it is derived with this section's rules and, like the generator's cell path, stays out of the
  seed-path ledger. The path of one row's NULL draws for a dependency that draws them per row, `("sim", sim_id,
  "dependency", R, "row", rowIndex)`, has one ordinal, the row index: its key leaves the index out and the
  counter carries it, as for the cell path. It stays out of the ledger too.
- `Experiment.spec.assignment.seed` roots the experiment's path as KERNEL-SPEC §3 says, with `flux-seed/2` in place
  of `flux-seed/1`.

## 3. Philox4x64-10

Random123's function (Salmon, Moraes, Dror and Shaw, "Parallel random numbers: as easy as 1, 2, 3", SC11).

```text
M0 = 0xD2E7470EE14C6C93   M1 = 0xCA5A826395121157      multipliers
W0 = 0x9E3779B97F4A7C15   W1 = 0xBB67AE8584CAA73B      key increments
mulhilo(a, b)  = the high and the low 64-bit word of the 128-bit product a * b
round(c, k):   (hi0, lo0) = mulhilo(M0, c0)
               (hi1, lo1) = mulhilo(M1, c2)
               c = (hi1 XOR c1 XOR k0, lo1, hi0 XOR c3 XOR k1, lo0)
Philox4x64-10(c, k): ten rounds; before each round but the first, k0 = k0 + W0, k1 = k1 + W1 (mod 2^64)
```

Counter and key word 0 is the one Random123 and numpy call `v[0]`. The streams vector file holds Random123's three
published known-answer vectors. `numpy.random.Philox` computes the same function, with one difference of position: it
steps its counter before it makes a block, so `Philox(counter=c)` first returns the block of `c + 1`. Its counter
carries from word 0 into word 1, so blocks of consecutive rows are consecutive, and a column's draw `d` at attempt 0
for a slice of rows is one call.

## 4. Integer draws (replaces the draws of KERNEL-SPEC §4)

- `uniform53 = w0 >> 11`, from the draw's block at attempt 0.
- `bernoulli(p)` and `categorical(levels)`: KERNEL-SPEC §4's rules, unchanged, on that `uniform53`.
- `bounded(n)`, for `1 <= n <= 2^64`: for `attempt = 0, 1, ..., 63`, take `w0` of the draw's block at that attempt and
  `m = w0 * n` (128 bits); the first attempt with `m mod 2^64 >= 2^64 mod n` gives `m >> 64` (Lemire's test,
  "Fast random integer generation in an interval", ACM TOMACS 29(1), 2019). If all 64 attempts are rejected, the
  result is the last `w0 mod n`, KERNEL-SPEC §4's documented fallback. This replaces the fixed 64-word budget: each
  attempt has a counter of its own, so no other draw's words depend on how many attempts were needed.
- `permutation(n)`: KERNEL-SPEC §4's Fisher-Yates (`i` from `n - 1` down to `1`, `j = bounded(i + 1)`), its `k`-th
  swap drawn at index `first + k`.
- `poisson(mean)`, for `mean >= 0` (`FLX-5021` otherwise): `0` for a mean of zero. Otherwise, once per
  declaration, in `decimal` at 50 digits rounding half-even, kernel `0.1.0`'s sums:
  `term_0 = c_0 = exp(-mean)`, then for `k = 1 .. cap - 1`, `term_k = (term_{k-1} * mean) / k` and
  `c_k = c_{k-1} + term_k`, where `cap = floor(mean + 10 * sqrt(mean) + 10)` (KERNEL-SPEC §4's cap). The thresholds
  are `t_k = ceil(c_k * 2^53)`, the product taken exactly (70 digits hold it). The draw is the smallest `k` with
  `uniform53 < t_k`, or `cap` when there is none: an integer search, so it vectorizes. Kernel `0.1.0`'s search
  compares the same sums with its uniform rounded to 50 digits, so the two could differ only for a uniform within
  about `10^-50` of a threshold; the vectors find none at any threshold of the means they test.

KERNEL-SPEC §4's "never" list holds, and grows: no libm or numpy transcendental function (`exp`, `log`, `erf`,
`np.exp`, `np.log`, ...) on a digest path, binary64 ones included. Two of §4's rules give way. Rejection is allowed
in the one form above, on the draw's own attempts. A branch on a binary64 value is allowed inside section 5's
transforms, whose values are reproducible bit for bit.

## 5. Continuous draws in binary64 (replaces `truncated_normal` and `exponential` in KERNEL-SPEC §4)

### 5.1 The arithmetic

IEEE 754 binary64 with rounding to nearest, ties to even. Every operation is one correctly rounded IEEE operation
(addition, subtraction, multiplication, division, square root, comparison, an exact `frexp`, an exact conversion),
taken in the order written. Two operations are never fused into a multiply-add, operations are never reassociated,
and no intermediate is held at another precision. A `decimal` value becomes binary64 by rounding to nearest, ties to
even. These rules are what make the bits the same on every operating system, CPU and numpy release; a compiler that
fuses multiplies and adds changes them, and CPython's own C copy of AS241 is compiled that way (ADR 0010).

No intermediate may be subnormal. The bounds of 5.3 and 5.4 make sure none is, and a process whose floating-point
environment flushes subnormal results to zero is refused before it computes a draw (`FLX-5050`, registered with the
implementation): half of `2^-1022`, computed while the process runs (never a constant a compiler can fold), must not
be zero, both in plain binary64 arithmetic and on the array path that computes draws (numpy's, or a SIMD unit's).
Every process checks, workers included. The check catches flush-to-zero; a mode that reads subnormal inputs as zero
changes nothing once no intermediate is subnormal.

### 5.2 The logarithm and Φ⁻¹

The logarithm of a positive normal binary64 `x`, by the method of fdlibm's `e_log.c` (Sun Microsystems, 1993):

```text
(m, e) = frexp(x)                          x = m * 2^e, 0.5 <= m < 1
if m < SQRT_HALF: m = m * 2, e = e - 1     SQRT_HALF = 0x3fe6a09e667f3bcd, the binary64 nearest sqrt(1/2)
k = e as binary64
f = m - 1
s = f / (2 + f)
z = s * s
w = z * z
t1 = w * (Lg2 + w * (Lg4 + w * Lg6))
t2 = z * (Lg1 + w * (Lg3 + w * (Lg5 + w * Lg7)))
r = t2 + t1
hfsq = (0.5 * f) * f
log(x) = k * ln2_hi - ((hfsq - (s * (hfsq + r) + k * ln2_lo)) - f)
```

`ln2_hi`, `ln2_lo` and `Lg1` to `Lg7` are fdlibm's constants, by bit pattern in the transforms vector file.

Φ⁻¹ of `0 < p < 1` is Wichura's AS241, PPND16 (Applied Statistics 37(3), 477 to 484, 1988), in the order of
operations of CPython's pure-Python `statistics.NormalDist.inv_cdf`:

```text
q = p - 0.5
if |q| <= 0.425:   r = 0.180625 - q * q;   return (A(r) * q) / B(r)
t = sqrt(-log(p if q <= 0 else 1 - p))
if t <= 5:         t = t - 1.6;   x = C(t) / D(t)
else:              t = t - 5;     x = E(t) / F(t)
return -x if q < 0 else x
```

Each of `A` to `F` is a polynomial of degree 7, evaluated as `((c7 * x + c6) * x + ...) * x + c0`, its coefficients
highest power first by bit pattern in the transforms vector file (`B`, `D` and `F` end in `1.0`).

### 5.3 The truncated normal

KERNEL-SPEC §4's refusals come first and hold (`FLX-5021`): a negative `stddev`, `lo` above `hi`, an interval that
holds no value at its scale. A `stddev` of zero keeps KERNEL-SPEC §4's rule, the mean quantised and clamped, and
none of what follows applies to it. For `stddev > 0`, once per declaration, in `decimal` at 50 digits rounding
half-even:

```text
a = (lo - mean) / stddev,  b = (hi - mean) / stddev
mirror = a > 0;  if mirror: (a, b) = (-b, -a)
cdfA = Φ(a),  sfB = Φ(-b),  mass = Φ(b) - Φ(a)
loUnits = ceil(lo * 10^scale),  hiUnits = floor(hi * 10^scale)
```

Φ is kernel `0.1.0`'s `normal_cdf` (`flux_engine/core/rng.py`) at 50 digits: through the complementary error
function of a non-negative argument, by the all-positive series of `erf` up to 4 and the continued fraction of `erfc`,
200 levels deep, above it. That function is normative for Φ here, and the transforms vector file pins its binary64
rounding for every declaration there.

Kernel `0.2.0` refuses (`FLX-5021`) what binary64 cannot hold, which is stricter than kernel `0.1.0`:

- an interval with `0 < mass < 2^-969`, which holds too little of its distribution;
- `|loUnits|` or `|hiUnits|` above `2^52` (at six places, a bound beyond about `4.5e9`);
- a `scale` above 22, beyond which `10^scale` is not exact in binary64;
- a `stddev` whose binary64 value lies outside `[2^-900, 2^900]`, or a `mean` that is not zero and whose magnitude
  lies outside it.

A `cdfA` or `sfB` below `2^-1022` is taken as zero. Then `cdfA`, `sfB`, `mass`, `mean`, `stddev` and `10^scale` are
rounded to binary64 once. With these bounds every intermediate below is zero or a normal number.

Each draw, from its `uniform53`:

```text
u = uniform53 * 2^-53                                    exact
if mirror: u = 1 - u                                     exact
if mass <= 0:                       the draw is the LOWER END
lower = cdfA + u * mass
if lower <= 0.5:
    if lower <= 0:                  the draw is the LOWER END
    z = Φ⁻¹(lower)
else:
    upper = sfB + (1 - u) * mass    never zero, see below
    z = -Φ⁻¹(upper)
if mirror: z = -z
value = mean + stddev * z
units = clamp(roundTiesToEven(value * 10^scale), loUnits, hiUnits)
```

The lower end is `loUnits` and the upper end `hiUnits`, the other way round when `mirror`: an end is taken whole,
with no binary64 arithmetic, as kernel `0.1.0` takes a bound. `lower` is zero only when `cdfA` is taken as zero,
`uniform53` is 0 and the plan is not mirrored. `upper` is never zero: unmirrored, `(1 - u) * mass` is at least
`2^-53 * mass`, and mirrored, `sfB = Φ(-b)` is above one half. The vectors record a `z` for every draw; at an end it
is that end's standardised bound in binary64, negated when mirrored, for information only. The draw is `units * 10^-scale` as a decimal at `scale`;
an INT column takes `units`. A draw in the upper half of the
interval goes through that tail's own probability, never through one minus a number close to one, which in binary64
would lose most of a far tail's digits. An implementation may compute `upper` on every draw and choose afterwards;
the result is the same.

What ADR 0010 measured, informative: against KERNEL-SPEC §4's decimal value before rounding, the largest error is
3.5e-8 of a step of the 2^-16 statistics grid (KERNEL-SPEC §12), and every sampled draw rounds to §4's value at the
declared scale. The order promise, which the property test states: at the declared scale, a larger `uniform53` never
gives a smaller value when the two inputs are more than three apart.

### 5.4 The exponential

```text
x = -log(1 - u) / rate           u = uniform53 * 2^-53, 1 - u exact, log as 5.2
units = roundTiesToEven(x * 10^scale)
```

`rate` is rounded to binary64 once per declaration. A `rate <= 0` is refused (KERNEL-SPEC §4), and, stricter than
kernel `0.1.0`, so are (`FLX-5021`): a `scale` above 22; a rate whose binary64 value lies outside `[2^-900, 2^900]`;
and a rate for which `(37 / rate) * 10^scale`, computed in binary64, exceeds `2^52`, since `-log(2^-53)` is below 37
and so no draw's units then exceed it.

## 6. Identifiers (replaces kernel `0.1.0`'s derivations of them)

### 6.1 Generated identifiers

SEAM-FIDELITY-SPEC section 1 asks that an identifier column be derived from `(H, ordinal)`. Kernel `0.1.0` derives it
as a sha256 per value (`flux-gen/1`, in `generator/rows.py`); kernel `0.2.0` derives it from Philox:

```text
key    = sha256(b"flux-gen/2" + NUL + H_bytes + NUL + key_label(cell path))[0:16]
digits = the four words of Philox4x64-10((row, 0, 0, 0), key), each as 16 lowercase hex digits, w0 first
```

The identifier is `digits[0:length]`, `1 <= length <= 64`. A UUID takes `d = digits[0:32]` laid out as kernel `0.1.0`
lays it out, an RFC 9562 version 8 UUID: `d[12]` becomes `8`, `d[16]` becomes the hex digit of `(d[16] AND 3) OR 8`,
and the 32 digits are written `8-4-4-4-12` with hyphens. The key
reads `H` and the column's path, never the seed, so an identifier is derived from `(H, ordinal)` as the fidelity
specification requires. For a fixed key, Philox is a bijection of the counter, so the rows of one column get distinct
64-digit identifiers.

### 6.2 Subject and event identifiers

A subject's id and an event's id come from the seed tree (`derive_identifier` in `core/seedtree.py`), not from a
column. Kernel `0.2.0` keeps kernel `0.1.0`'s rule for them, on the `0.2.0` root:

```text
id = hex(sha256(b"flux-seed/2" + NUL + b"id" + NUL + root + NUL + label(path)))[0:length]
```

`label(path)` is KERNEL-SPEC §3's full label, ordinals included, and the path need not be canonical (a subject's id
path, `("world", world_id, "subject", ordinal, "id")`, is not). One sha256 per subject or per event is not a cost that
batching would change.

### 6.3 A generator plugin's seed

An expose the Simulation declares under `generators` (ADR 0032) has the columns the engine does not derive generated
by a plugin, which is handed a 32-byte seed with its request. The seed is a hash in the form of section 6.2, under its
own tag:

```text
seed = sha256(b"flux-seed/2" + NUL + b"plugin" + NUL + root + NUL + label(("sim", sim_id, "gen", exposeId)))
```

`label(path)` is KERNEL-SPEC §3's full label, so `sim_id` and `exposeId` are NFC-normalised and may hold neither
separator. The whole digest is the seed; nothing is drawn from it by the engine, and a plugin takes its values from it
as it likes. It reads the run's `root`, so a sweep moves a plugin's values as it moves every draw of the engine's. The
path is read only for an expose declared under `generators`, and its tag `plugin` is one no other derivation of
section 6 uses, so it is an additive path in the sense of section 12: a bundle that declares no plugin draws nothing
on it and keeps every digest. Kernel `0.1.0` derives no such seed and refuses the declaration (`FLX-3105`).

### 6.4 Identifiers that follow a format

A column the Simulation lists under `identifiers` (ADR 0030, SEAM-FIDELITY-SPEC section 2) takes its values from the
patterns of its contract's `identifierFormat`, in place of section 6.1's digits and of the identifier key layout of
KERNEL-SPEC §8.2. Each alternative of the format gives one pattern per prefix, in order. A pattern's **label** is its
prefix in mask syntax, a backslash before each `9`, `A`, `X` and backslash of it, then its mask, so a label is itself a
mask: the prefix `LEGACY-` before the mask `A9-99AA` is `LEG\ACY-A9-99AA`. In a mask a backslash makes the next
character stand for itself, and is no character of the value.

A pattern of `d` nines, `a` letters and `x` alphanumerics holds `D = 10^d * 26^a * 36^x` values. A number `v < D` is
written in the mask's mixed radix, the last symbol least significant: a `9` takes `0` to `9`, an `A` takes `A` to `Z`,
an `X` takes `0` to `9` then `A` to `Z`, and a literal stands for itself.

Over `n` rows (the emit's after `--scale`; for a history's natural entity, its entities), with `share_g` the exact share
of pattern `g`:

```text
c_g   = the largest-remainder rounding of n * share_g, a tie to the earlier pattern
j     = permute/2(K_rows, n, i)                      the position of row i
g     = the pattern whose run of c_g positions, in pattern order, holds j;  r = j - start_g
value = the pattern's prefix, then permute/2(K_g, D_g, r) written in its mask
K     = sha256(b"flux-gen/2" + NUL + H_bytes + NUL + key_label(path))
path  = ("sim", sim_id, "gen", exposeId, "row", i, "rule", R)
R     = the canonical JSON of ["format", column, "rows"] for K_rows,
        and of ["format", column, "pattern", label] for K_g
```

`K` is the whole 32-byte digest, which `permute/2` takes. Both maps are permutations and no two patterns share a value,
so no two rows do. The keys read `H` and the column, never the seed, so nothing is drawn and the column holds still
across a sweep, as section 6.1's does. A pattern whose `c_g` exceeds its `D_g`, or whose `D_g` exceeds `2^256`, is
refused before a row is made (`FLX-3422`). The label `["format", ...]` is new and only the `identifiers` key reads it,
so section 12 holds: a bundle without the key keeps every byte. Kernel `0.1.0` refuses the key (`FLX-3105`).

In a history the listed column is its natural key or a key of its versions. Any other column is carried (section 8.4):
each entity's versions repeat one value, so neither the values' uniqueness nor the patterns' shares would hold over the
rows, and it is refused (`FLX-3105`).

A clone (section 8.8) makes no new value of a format, whose counts are dealt over genesis's rows: a history whose
natural key follows one goes on with its entities' keys, and a continued stream with a column of its own that follows
one, its key or another, is refused (`FLX-3403`). So is a history with `arrivals` whose natural key follows one: a new
entity needs a new key.

### 6.5 Text cells written by a pinned Faker

A column the Simulation lists under `text` (ADR 0030 sections 5 and 6, SEAM-FIDELITY-SPEC section 3) takes each value
from one call of a Faker formatter, whose random draws come from the cell's own rule stream:

```text
path  = ("sim", sim_id, "gen", exposeId, "row", i, "rule", R)      R = the canonical JSON of ["text", column]
position 0        the locale: categorical over the declared shares (section 4), only when two or more are declared
positions 1, ...  Faker's draws, one position for each value drawn
```

The stream is keyed with the row emptied and counted by the row (section 2), so a cell depends on its row and nothing
else, and any `--jobs` or `--shard` gives the same bytes. A column's `nullFraction` draws at index 0 of the cell's own
path, as for every column, and a NULL cell reads nothing here. The generator is the one Faker's `Factory.create(locale)` makes, with
its default providers and weighting, and it is given a random source whose methods read the next position `p`:

| Call | Value |
|---|---|
| `random()` | `uniform53 / 2^53` |
| `getrandbits(k)`, `0 <= k <= 256` | the first `k` bits of the block of `(i, 0, p, 0)`, `w0` first, most significant bit first |
| `randrange(start, stop, step)`, `randint(a, b)`, `choice(seq)` | the value of the range, or the element, at `bounded(m)`, `m` the number there are |
| `choices(population, k=n)` | `n` positions, each as `choice` |
| `choices(population, weights, k=n)` | `n` positions, each the first element whose running sum exceeds `uniform53 * total / 2^53`; a weight is the exact rational its binary64 is, and the sums and the comparison are exact; `cum_weights` in place of `weights` gives the running sums themselves |

Every other method refuses, and so do an empty choice, a weight below zero and a total of zero. A cell takes at most
4,096 positions from 1. A value is written in NFC, as every string of a row is (KERNEL-SPEC §9). One that is no string,
holds a lone surrogate, or is longer than its column's declared type allows is refused by row (`FLX-3424`), and nothing
is repaired.

So a value depends on Faker's code and data, which the declared version fixes, and on these words, which
`tests/vectors/text-vectors.json` fixes. It does not depend on the Python version, whose `random` promises only
`random()` across versions. A run under another Faker is refused (`FLX-3423`). The table `text/1` names the formatters
and locales a column may use: 25 formatters and the 110 locales of Faker 40.54.0, 2,589 pairs. The other 161 are left
out: 17 call `sample` or `uniform`, 3 do not exist, 25 are the renamed locale `fr_QC`, 2 `catch_phrase` pairs return
their own template, 10 `country` lists hold garbled names, 103 `prefix` and `suffix` pairs only ever return an empty string, and
`city` under `it_IT` moves with `PYTHONHASHSEED`. A pair that is left in can still give an empty string on some rows,
as `company_suffix` does under `zh_TW`.

In a history a text column is carried (section 8.4): it is drawn on an entity's first version and repeated on the
others. A clone (section 8.8) draws a continued event's text at that row's own number, and a new entity's at its first
version's row `N + m`, which its later versions repeat.

## 7. `permute/2` (replaces the round function of KERNEL-SPEC §4.1)

The split, the four alternating Feistel rounds and cycle walking of KERNEL-SPEC §4.1 hold. Only the round function
changes:

```text
roundKey = sha256(b"flux-permute/2" + NUL + key + NUL + domain.to_bytes(33, "big"))[0:16]
F(i, y)  = w0 + w1 * 2^64 of Philox4x64-10((y mod 2^64, y >> 64, i, 0), roundKey)
```

A half of a domain of at most `2^256` holds at most 128 bits, so `y` fits the counter's first two words.

## 8. Related tables under `0.2.0` (KERNEL-SPEC §8.2)

KERNEL-SPEC §8.2 holds, with three substitutions, and a relationship that declares how many children each parent has
is laid out by section 8.1:

- `k = sha256(b"flux-key/2" + NUL + H_bytes + NUL + label(...))`, the same label, in place of `flux-key/1`;
- `permute/2` (section 7) in place of `permute`;
- a `uniform` pick is section 4's `bounded(parentRows)` on the first `fromColumn`'s cell: draw index 1 when that
  column declares a `nullFraction`, whose null draw is index 0, and index 0 when it declares none;
- a `weighted` pick (the `links` entry's `weight`) draws one `uniform53` `u` at that same draw index, and the parent
  row is the first row `i` with `u < T_i`, `T_i = floor(2^53 * (w_0 + ... + w_i) / W)` on exact integers, found by
  bisection over the thresholds of the parent's final weights in row order.

A conditional link (KERNEL-SPEC §8.2, the Simulation's `links` key) and a bridge table's pair layout (the `bridges` key,
with `permute/2` and `flux-key/2` as above) are generated under `0.2.0` only; kernel `0.1.0` refuses either key with
`FLX-3105`, naming the kernel. So is an association table (the `associations` key, section 8.7).

### 8.1 Children per parent: the counted layout

A relationship that a `counts` entry of the Simulation names, or that an expected-count hook returns a member for
(ADR 0016), does not pick a parent per child row. Its child rows take their parents from a layout that gives each
eligible parent a whole number of children. The layout is a pure function of its inputs and draws no value.

A plan that uses a counted layout replays only on engine 0.10.0 and later. Kernel `0.2.0` did not change: the layout is read only for a bundle that declares a `counts` entry or an expected-count hook, in a key the earlier engines did not read, so every other bundle draws what it drew before (section 12).

**Inputs.** `N` is the child's rows and `P` the parent's rows, both after `--scale`. `E` is the eligible parents,
the parent rows on which `parentWhen` is TRUE on the parent's final row, or every parent row when the entry has no
condition, in row order. The rank `r` of an eligible parent is its position in `E`, and `e = |E|`. `m` is
`minChildren`, `0` when it is not declared.

**The key.** `K` is the whole sha256 digest whose first 16 bytes are `key(path)` of section 2,
`K = sha256(b"flux-seed/2" + NUL + root + NUL + key_label(path))`, 32 bytes, for the path

```text
("sim", sim_id, "gen", exposeId, "count", relationship)
```

where `exposeId` is the child's. The path has no ordinal part, so its whole path is its key label and both counter
ordinals are `0`. `K` is the `key` that `permute/2` (section 7) takes, which, like `flux-key/2`'s, is 32 bytes.
Like the cell path, the path stays out of the seed-path ledger. For `e >= 1`,

```text
sigma(r) = permute/2(K, e, r)
```

**The shape** (`children`). Its classes are taken in declared order. Levels must be strictly ascending whole numbers
of at least `0`, and bin edges strictly ascending whole numbers of at least `0` (`FLX-3403` otherwise). A level class
is `[v, v]`. Bin `k` is `[edge_k, edge_{k+1} - 1]`, except the last bin, which holds its upper edge too: from the
second to last edge to the last. The parents
of each class are `n_k = LRM(e, weights)` (KERNEL-SPEC §5), with class `k` keyed by `k` written in decimal and
zero-padded to the width of the largest class index, so that NFC order is class order. The slots `0 .. e - 1` are laid
out class by class, and the `j`-th slot of class `k`, for `j` from `0`, holds

```text
v = lo_k + floor(j * (hi_k - lo_k + 1) / n_k)
```

so slot values never decrease with the slot.

**Expected counts.** Rank `r` has an expected count `x_r`, a non-negative rational:

- a shape and no hook: `x_r = v_sigma(r)`, the value of slot `sigma(r)`;
- a hook and no shape: `x_r = e_r`, the hook's exact rational for that parent;
- a hook and a shape, the rank coupling: the ranks are ordered by `(e_r, sigma(r))` ascending, and the `i`-th rank in
  that order takes the value of slot `i`. When every `e_r` is equal this is exactly `v_sigma(r)`;
- neither: `x_r = 1`.

The rank coupling is what a history's versions take under a plan without `versionCounts`. A plan with
`versionCounts: "fit"` gives the versions of a history with a shape to its entities by the fit rule of section 8.4,
which reads no expected count; the multiset of counts is the layout's either way.

**Given a class** (a `counts` entry with `given`, ADR 0037 decision 4; kernel `0.2.0` only). The entry names a column
of the parent and a weight list for each of its classes over the shape's classes (SEAM-FIDELITY-SPEC section 3), a class
with no list taking the shape's own weights. The classes of the column are its declared levels in NFC order, or its
bins in order, and a parent's class is that of its value on its final row (the bin the value falls in, for a column
drawn from bins). `E` is split into `E_l`, one for each class `l`, keeping `E`'s order. Class `l` has its own count
classes `n_(l,k) = LRM(|E_l|, weights_l)`, keyed as above by `k`, and the slots `v_(l,i)` of the formula above over
`|E_l|`, from `i = 0`. `sigma` is `permute/2(K, e, r)` as before, taken over the whole of `E`. The ranks of `E_l`
in ascending order of `sigma` take `v_(l,0), v_(l,1), ...` as their expected counts. With a hook, the ranks of
`E_l` are ordered by `(e_r, sigma(r))` ascending instead, and the `i`-th takes `v_(l,i)`: the rank coupling applies
within each class. A class with no eligible parent has no slot, and a value of the column that is no class of it is
`FLX-3403`. The minimum, the allotment and the rows below are unchanged. No seed path is added: `K` is the key of the
`count` path, so the declaration meets the four conditions of section 12 as a declaration that adds no path does,
and a `counts` entry with no `given` lays out exactly as before. The vector file `tests/vectors/kernel2-counted-given-vectors.json`
pins layouts with given classes (section 11), and the `countedLayouts` of the streams vectors keep their bytes.

**The minimum.** `S = N - m * e`, and `S < 0` is `FLX-3403`, as is `e = 0` with `N > 0`. Then `y_r = max(x_r - m, 0)`
and `Y` is the sum of the `y_r`. If `Y = 0` and `S > 0`, every `y_r` is `1`.

**The allotment**, on exact integers, the rationals scaled to a common denominator. Each rank takes
`a_r = floor(S * y_r / Y)`. The `S - sum(a)` ranks with the largest remainders `(S * y_r) mod Y`, compared exactly,
take one more each, a tie going to the lower rank. The count `c` of an eligible parent is `m + a_r`, and of every
other parent `0`.

**The rows.** `C_p` is the sum of `c` over the parent rows before parent row `p`, in row order. Parent `p` owns the
child rows `C_p .. C_p + c_p - 1`, and child row `i` takes the parent whose run holds it, found by bisection over
`C`. The siblings of a parent are consecutive child rows.

**A `one_to_one` relationship** gives no parent more than one child. The allotment above gives each rank
`c_r = m + a_r`; where some `c_r` exceeds `1`, the layout keeps `min(c_r, 1)` for every rank and moves the children
above one: with `D = sum(max(c_r - 1, 0))`, the `D` spare children go one each to the ranks whose kept count is `0`,
those with the largest `y_r` first (the `y_r` of the allotment, after the replacement by `1` when every `y_r` is `0`),
a tie going to the lower rank. When no `c_r` exceeds `1`, `D = 0` and the layout is the allotment. So with `N <= e`
the layout never refuses, and the counts still total `N`. `N > e` is `FLX-3403`, as is `m > 1`. The cap is what lets
the rounding of `N` and of a shape's classes under `--scale` leave one child more than the parents of class `1`
without refusing.

**The hook draws nothing.** An expected-count hook is a pure function of the parent row, its final row and the
plan. It consumes no draw index on any path, and the key `K` is the same with or without it.

**Section 12.** The layout is additive. Its address is new, the literal `count` at the position where no other shape
has one; it is read only for a bundle that declares a `counts` entry or a hook; nothing that exists moves, the
foreign key column's own stream and every other cell's draws included; and the vector file pins its words: the key
label, the key, `sigma`, the slots, the counts and the offsets of chosen layouts (section 11).

### 8.2 Parent aggregates over a counted relationship

A contract `derive` with `aggregate` whose `via` relationship is on the counted layout (section 8.1) takes, for parent
row `p`, the summary of the children `C_p .. C_p + c_p - 1` of the child's rows. The layout is worked out through the
child plan's own foreign key for `via`, so the summary and the child's own pass see one layout. Each child row is read
as the child's own pass writes it: its cells, its rules, dependencies and `given` columns, over the run in one call
(`generate_row_slice`), in chunks for a long run. The semantics are EXPR-SPEC-2 section 5's: `count` is the number of
children for which `filter` is TRUE, every child when there is none; `sum`, `min` and `max` run over the children whose
`column` is not NULL and for which `filter` is TRUE, and are NULL when there are none; and `ifNone` replaces a NULL
summary. The arithmetic is exact, at the column's scale, and a value that does not fit the column is `FLX-6112` when
the row is made.

A summary draws nothing and takes no path, so no stream and no draw index moves. It is a step of the parent's rules,
ordered by EXPR-SPEC-2 section 10, and the parent's rows are made a row at a time, like a rule that reads through a
link. Each process that makes a slice of the parent makes the children of that slice's parents.

The parent's plan document has a `sums` member, a list of `{expose, relationship, generatorDigest}` for each summed
child plan, present only when the plan has a summary, so a plan with none keeps every byte. The child reads the
parent's plan as it is before its `sums` are attached, so no plan or digest holds itself. A child that reads a column
a summary sets, or a column a rule of the parent computes from one, through a path is a cycle, `FLX-6208`, raised at
plan time; the copy of the parent that a child reads has no sums, and the refusal is what guarantees nothing reads
them there. An expose other than a child that reads such a column through a link is `FLX-6210`.

**Section 12.** Nothing new is read for a bundle that declares no summary: the plan has no `sums`, and no path or draw
is added.

### 8.3 Exact allocation

A column whose fidelity declaration holds `allocation: exact` (SEAM-FIDELITY-SPEC section 2) gives each of its classes
exactly its share of the expose's rows, in place of a share each row draws for itself. The layout is a pure function of
the rows `N`, the column's declaration and the key, and it draws no value. `N` is the expose's rows after `--scale`.

A plan that uses an exact allocation replays only on engine 0.10.0 and later. Kernel `0.2.0` did not change: the allocation is read only for a column that declares `allocation: exact`, in a key the earlier engines did not read, so every other bundle draws what it drew before (section 12).

**The column.** It is drawn from `levels`, with `levelWeights` or, where the column declares none (a categorical column declared by a `support` only), the equal weights of
its declared support levels; from `bins` with `binWeights`; or from `levelWeightsGiven` or `binWeightsGiven` given a column
that is itself exact (the last case below). Its classes are its levels in NFC order of their names, the order a
categorical draw keys them in, or its bins in edge order. When the
column declares a `nullFraction` above 0, NULL is one more class, the last. The weights are read as exact rationals:
the declared ones, normalised to sum to 1, and, with a NULL class, scaled by `1 - nullFraction`, the NULL class taking
`nullFraction`. The class weights then sum to 1 exactly.

**The counts.** `n_k = LRM(N, weights)` (KERNEL-SPEC §5), class `k` keyed by `k` in decimal zero-padded to the width
of the largest class index, so that NFC order is class order and a tie goes to the lower class, as in section 8.1. A
class of weight 0 holds no row.

**The key.** `K` is the whole sha256 digest whose first 16 bytes are `key(path)` of section 2,
`K = sha256(b"flux-seed/2" + NUL + root + NUL + key_label(path))`, 32 bytes, for the path

```text
("sim", sim_id, "gen", exposeId, "allocate", column)
```

The path has no ordinal part, so its whole path is its key label and both counter ordinals are `0`. `K` is the `key`
that `permute/2` (section 7) takes. Like the cell path, the path stays out of the seed-path ledger.

**The slots.** The slots `0 .. N - 1` are laid out class by class: class `k` holds the `n_k` slots from
`start_k = n_0 + ... + n_(k-1)`. Row `i` takes the class of the slot `s_i = permute/2(K, N, i)`.

**Given an exact column.** Let `g` be the column the column `c` is given, with the key `K_g` of its own path, and let
`g` be exact with the class counts above. Row `i`'s parent class `l` is the class of its slot
`s_g = permute/2(K_g, N, i)`. Its index in the group of `l` is `j = s_g - start_l`, where `start_l` is the first
slot of class `l` in the layout of `g`, and the group's size is `n_l`. The child classes in the group have the counts
`LRM(n_l, weights given l)`, where `weights given l` is the row of `levelWeightsGiven` (or the list of
`binWeightsGiven`) for the level `l`, normalised, with the keys and tie rule above. Row `i` takes the child class of
the slot `permute/2(K_c, n_l, j)`, laid out class by class within the group, `K_c` being the key of the child column's
own path. A group of one row is `permute/2` over a domain of 1, which is 0, so the row takes the first child class
that holds a row. A given column is a categorical with no `nullFraction` (SEAM-FIDELITY-SPEC section 2), so a parent
class is never NULL: an exact column that declares a `nullFraction` and is named by another column's `given` is
refused as every such given column is (`FLX-3402`). A child that declares its own `nullFraction` has NULL as its last
class in every group, with its weight scaled as above.

**What a cell draws.** Every draw keeps its index (section 2). A cell makes its null draw when the column declares a
`nullFraction`, then its `categorical` draw (for a histogram, the bin), and, for a histogram, the `bounded` draw of
its value inside the bin, exactly as it does without `allocation`. The null draw and the `categorical` draw are made
and not read: the class comes from the layout. A histogram's value inside its bin is the `bounded` draw it always
makes, at its own index, so the value draw is the word it would have been. A row of the NULL class is NULL, and the
value draws of that row are made and not read, as they are for a cell whose null draw fired.

**Refusals.** Kernel `0.1.0` refuses the key, naming the kernel (`FLX-3105`), and so does a value other than `exact`.
A histogram that declares neither `binWeights` nor `binWeightsGiven` has no weights to allot by and is
`FLX-3402`. A column that declares `allocation` with a family other than a categorical or a histogram (a mean and a standard
deviation, a rate, an identifier), a column given a column of a linked row
(`given: <relationship>.<column>`), a column given a column that is not exact, a column given several columns, and
a column given an exact column that is itself given another are `FLX-3402`, the code for declared statistics that do
not parameterise the chosen family: the layout needs the weights it allocates by. A column that is not exact and is
given an exact column reads the class of that column's slot, the level the exact column holds in the row.

**Properties.** Every class holds exactly `n_k` rows. Under `given`, every pair of a parent class and a child class
holds exactly its count `LRM(n_l, weights given l)` within the group of the parent class, so each class of the child
holds the sum of those counts over the groups, and each parent class holds exactly its `n_l` rows.

**Section 12.** The layout is additive. Its address is new, the literal `allocate` at the position where no other
shape has one; it is read only for a column that declares `allocation`; nothing that exists moves, every other cell's
draws and the column's own stream included; and the vector file pins its words: the key label, the key, the counts,
the slots and the class of chosen rows, and for the given case the group sizes and every pair's count (section 11).

### 8.4 Versions per entity and their instants (ADR 0017)

A Simulation whose namespace carries a `history` entry for an emit (SEAM-FIDELITY-SPEC section 3) lays that emit out
as a chain of versions per entity. The layout, the chains, the ended entities and the change reasons are a pure
function of the plan and the seed tree. Every draw is addressed by an entity and a version, and nothing here reads
`spec.timeBounds.end`.

**The two layouts.** The emit's rows are laid out with section 8.1's counted layout twice, one inside the other, by
`counted_layout` as it stands:

1. *Entities per parent.* With a `parent`, the entities are the children and the parent's rows the parents:
   `A = counted_layout(K_A, P, E, shape, minimum, eligible, expected)`. `K_A` is the key, by section 2, of
   `("sim", sim_id, "gen", exposeId, "entities", relationship)`; `P` is the parent's rows and `E` the scaled
   `entities`; the shape, the minimum and the eligible parents are the `parent` entry's, read as a `counts`
   entry's, and an expected-count hook that returns a member for the relationship gives `expected` as it would for
   a `counts` entry. Without a `parent`, entity `e` has no parent and the entities' order is their index.
2. *Versions per entity.* The versions are the children and the entities the parents:
   `V = counted_layout(K_V, E, N, versions, 1, None, expected)`. `K_V` is the key of
   `("sim", sim_id, "gen", exposeId, "versions")`; `N` is the emit's scaled rows; the minimum is `1`. With a shape,
   `expected` is each entity's room, `until` less its first start, as an exact whole number of the chain's units,
   the expected counts of section 8.1, so the slot values go to the entities in the order of their room, the entity
   with the most room taking the most versions, the rank coupling of section 8.1. Without a shape, `expected` is
   none, so every entity counts alike and takes `floor(N / E)` or `ceil(N / E)` versions. The room reads drawn
   first starts and `until`, never the window. That is the rule of a plan without `versionCounts`; a plan with
   `versionCounts: "fit"` takes the rule below for a history with a shape.

**The fit** (`versionCounts: "fit"` in `plan.json`; a history with a shape only). The multiset of counts is that of
`V = counted_layout(K_V, E, N, versions, 1, None, none)`, which follows from `N`, `E` and the shape alone, and `c` is
its largest count. With entity `e`'s first start `a_e` drawn as below, its limit `L_e` the unit its chain must end
at (`until`, or, where the entry keeps to its parent's lifetime or the validity columns declare a range, the least of
`until`, the parent's last day `pe` and the end of the range, whichever binds, as the limit of the parent bound below),
`z = 1` under `closeLast` and `z = 0` otherwise, and `d_(e,j)` the length of version `j` (below), all exact integers of the chain's unit:

- the room is `r_e = L_e - a_e`, and the capacity is `cap_e = 1 + max { k in [0, c - 1] : d_(e,0) + ... + d_(e,k-1) <=
  r_e - 1 - z }`, the sum for `k = 0` being 0 and the maximum being 0 when no `k` qualifies;
- the priority is `p_e = permute/2(K_fit, E, e)`, `K_fit` being the key, by section 2, of
  `("sim", sim_id, "gen", exposeId, "versions", "fit")`, a path with no ordinal part, and `p` is a permutation of
  `0 .. E - 1`;
- the counts, sorted descending as `m_0 >= m_1 >= ... >= m_(E-1)`, go out in that order: `m_i` goes to the entity with
  no count yet, `cap_e >= m_i`, and the least `p_e`; when there is none, to the entity with no count yet that has the
  greatest `cap_e`, a tie to the least `p_e`.

The result is the count of each entity, whose offsets and child rows are those of a counted layout. The assignment
draws nothing new: `d_(e,j)` is the draw of the next paragraph. The capacity reads it for versions past the entity's own
count too, at the entity's own `change` addresses, which no counter reads or moves. Working `cap_e` out needs only
`d_(e,0)`, `d_(e,1)`, ... up to the first that takes the sum past `r_e - 1 - z`, and at most `(r_e - 1 - z) // m` of
them fit, `m` being the least length `length` gives. So the capacities read at most
`W = E * min(c - 1, (until - timeBounds.start - 1 - z) // m)` lengths, `until - timeBounds.start` in the chain's unit
being the widest room the declared values allow. When `W` is above `min(max(2^24, 512 * N), 2^30)`, the counts are
not fitted: they are the rank coupling's above, and the history's member of the plan document says `versionCounts: "rank"`, so its
digest differs from the fit's and from a plan without `versionCounts`. Kernel `0.1.0` refuses a history, so no plan
made under it records the marker. A plan with a history cut by `parent.lifetime` or a range applies the cap and pass
of the room below to the result, as it does to the rank coupling's.

Version row `i` is version `j = i - V.offsets[e]` of entity `e = V.parent_of(i)`, and entity `e` is a child of parent
row `A.parent_of(e)`. An entity's versions are consecutive rows and so are a parent's entities, so the rows run in
parent order, then entity order, then version order. More entities than versions is section 8.1's `S < 0`
(`FLX-3403`). The counts themselves, as a multiset, follow from `N`, `E` and the shape alone, so `c`, the largest
count an entity takes, is worked out at plan time from declared values. `--scale` keeps at least one entity and one parent row, so a history always has an entity. The natural entity's columns are laid out over the
entities as KERNEL-SPEC section 8.2 lays a key out over rows, the entity index standing for the row index, and every
version copies its entity's; so the check that a key's declared range holds its rows counts the entities, `E`, for a
history's emit. A key declared in bins whose weights count versions, as a profile measures them, takes at most as many
entities as a bin holds values: a bin that would take more takes its width, and the entities left over are allotted again over
the other bins by their weights with the same rule, until no bin overflows (`FLX-3403` only when the bins with a weight above
zero hold fewer values than `E`). The `parent` relationship's foreign key copies parent row `A.parent_of(e)` whole on every version of
`e` and draws nothing. The primary entity is either one column, laid out over the rows as before, or the natural
entity's columns and the start, the natural columns from the entity's key and the start from the chain; any other
primary key is `FLX-3403` in this version.

**The three keys.** A layout key and a permutation key are the full 32-byte key of a path with no ordinal part,
as section 8.1's key is: `K_A` and `K_V` above, `K_end` of `("sim", sim_id, "gen", exposeId, "ended")` and
`K_reason` of `("sim", sim_id, "gen", exposeId, "reason")`; a plan of the fit adds `K_fit` of
`("sim", sim_id, "gen", exposeId, "versions", "fit")`.

**The first start and the lengths.** The chain's unit is a whole day for DATE columns and a millisecond for
TIMESTAMP columns.

- The first start `a` of entity `e` is drawn at position 0 of `("sim", sim_id, "gen", exposeId, "history", e)` at the
  chain's unit inside `J = [timeBounds.start, until - c')`, where `c'` is `c` (the largest count, above), plus one
  under `closeLast`, in units: from the part of `start` inside `J` with one `uniform53`, as EXPR-SPEC-2 section 6
  draws a value inside an interval, or uniformly over `J` with one `bounded` at the same position when `start` is
  absent or no bin meets `J`. Which of the two an entity takes depends on `J` and the bins, never on a draw. So
  every entity has at least `c' + 1` units of room. An empty `J` is `FLX-3403` at plan time.
- The length `d_j` of version `j` is one `uniform53` at position 0 of `("sim", sim_id, "gen", exposeId, "change", e,
  j)`, drawn from `length` as EXPR-SPEC-2 section 6 draws a value from a histogram, at the chain's unit and in whole
  units of at least one. Every version draws its length, the last included, and the length of an open version is
  left unread, so no position depends on the count.
- The starts are `s_0 = a` and `s_(j+1) = s_j + d_j`.

**The fit.** Every start and every closed end lies before `until`. Let `k` be the entity's closed versions, `D` the
sum of their lengths and `room` the entity's room in units. When `D > room - 1`, the closed lengths are compressed on
exact integers: each keeps one unit, and the other `room - 1 - k` units are allotted over the closed versions in
proportion to `d_j - 1` by the Largest Remainder Method (KERNEL-SPEC section 5), a tie going to the lower version.
Since `k` is at most `c'` and the room at least `c' + 1`, every chain fits, and no drawn row is ever refused. The fit
reads `until` and drawn values only and draws nothing.

**The ends.** Under `chain: nextStart`, version `j` ends at `s_(j+1)`, a half-open interval. Under `dayBefore` it ends
the day before `s_(j+1)`, a closed interval, for DATE columns only, in which a one-day version, or a compressed one,
starts and ends on the same day. The last version of an entity that has not ended
is open: its end is NULL, or the entry's `openEnd`, and lies at `until`, inside the window.

**A length is a histogram.** Positions 1 to 255 of the `change` path stay reserved, so that a later record can draw a
length another way there, given the version's state, without moving any position.

**The ended allocation.** With an `end`, the eligible entities are, under `closeLast`, every entity, or with a
`column` every entity with at least two versions, and under `finalVersion` the entities with at least two versions.
Let `E'` be their number, `E` the number of all entities and `share` the entry's decimal. The share is a share
of every entity, and the entities that end are chosen among the eligible ones:

```text
n = min(LRM(E, [share, 1 - share])[0], E')       keyed "0" and "1"
entity of eligible rank r ends  <=>  permute/2(K_end, E', r) < n
```

With no eligible entity, none ends, and when fewer than the share's `n` are eligible every eligible entity ends. Under `closeLast` an ended entity's last
version is closed, with its own drawn length inside the fit, at `s_last + d_last` under `nextStart` and at the day
before, `s_last + d_last - 1` day, under `dayBefore`. Under `finalVersion` its last version
is a final version that carries the entry's `value` in `column` and stays open. The ending change is forced and draws
nothing.

**Plans written before the share moved.** Engine 0.11.1 and earlier took `share` of the eligible entities alone,
`n = LRM(E', [share, 1 - share])[0]`, with the same permutation. A plan states which count it was made with: `plan`
writes `historyEndShare: "entities"` into `plan.json` when an emit declares a history with an `end` that leaves an
entity ineligible (a `column`, or `finalVersion`), so the plan digest covers it. Every other plan has no key, since
with every entity eligible `E' = E` and the two counts are one. A recorded plan without the key replays the earlier
count, so a run id made before the change replays to the run digest it recorded; planning the same bundle again
carries the key, and moves the plan digest, the run id and the bytes of the history and of every table that reads
it. Any other value of the key is refused (`FLX-2102`). Kernel `0.2.0` did not change: the key is read only for a
bundle that declares such an `end`, and an engine without this paragraph ignores it, so it replays a plan that
carries the key to the earlier count and so to other bytes (section 12).

**Change reasons.** The ordinary changes are every version after an entity's first except an ending version,
numbered `t` in row order, `T` of them. With one tracked column it is the reason of every change. Otherwise the
`reasons` classes take `LRM(T, weights)` changes each, keyed as section 8.1 keys classes, and change `t` takes the
class of slot `permute/2(K_reason, T, t)`, the slots laid out class by class. The count per reason is known at plan
time without a draw. An entry with `untracked` `s`, a decimal above 0 and below 1 (`FLX-3403` otherwise, and with no
tracked column), adds one class at place `k`, the number of tracked columns, with weight `s`, and gives each tracked
class its weight times `1 - s`; one tracked column with no `reasons` has one class of weight 1. A change of the class
at place `k` moves no tracked column, draws nothing at `256 + c` and keeps every column but its validity window. The
key is read only where set, so an entry without it keeps its plan.

**The value draws.** The reason's column moves from its value on the previous version to a level drawn from that
level's row of `transitions`, one `categorical` at position `256 + c` of the version's `change` path, `c` the
column's place in `tracked`. Version 0 draws each tracked column's initial value at its own `256 + c`. The other
tracked columns carry their previous value. Positions 0 to 255 of the `change` path belong to the length: 0 is the
one `uniform53`, and 1 to 255 are reserved.

**Carried columns.** Every other column of the emit that the history does not set (not the entity's key, the
version's key, the parent's key, a validity column, the activation, a tracked column or the end column) and that no
rule sets takes, on every version, the value its own cell draws on the entity's first version row. The later rows'
cells are never drawn, which moves no draw, since every cell has its own counter. A foreign key other than the
parent's is picked on the first version row and carried too, and a read through its link reaches, on every version, the
row that pick named (ADR 0017, the second amendment of 2026-12-23). Rules run on each version row after these values.

**The parent bound.** An entry with `parent.lifetime: true` keeps each entity to the lifetime `[ps, pe]` of its parent
row (ADR 0017, amendment of 2026-11-24). `ps` and `pe` are the parent's start and last-day cells in the chain's unit
(a DATE end covers its whole day, so a millisecond chain reads it to the last millisecond of that day); `ps` is absent
for a NULL start, and `pe` when there is no end, the end is NULL or it is before `ps`, and an absent bound cuts
nothing. The parents' lifetimes are final cells read at plan time, so the entities per parent (above) are worked out
first. Every array below is a plan-time array over the entities, which a slice, `--jobs`, `--shard`, the column path and
the per-row path read alike. A bundle that does not declare the key keeps every byte.

- *The limit.* The chain of entity `e` must end at `limit = min(until, pe)`, which is `until` when `pe` is absent.
  With `z = 1` when an ended entity's last version is closed (`closeLast`, or no `end`, where only the forced
  entities below end), and `z = 0` otherwise, the entity's chain holds `room - z - 1` versions at most, where
  `room = limit - a` and `a` is its first start.
- *The interval.* The first start is drawn as above, at position 0 of its `history` path, from the part of `start`
  inside `[max(first, ps), limit - (c + z) - 1]` when that is not empty, with `first` the window's first unit,
  so an entity whose parent cuts nothing draws what it draws without the key. Otherwise it is drawn inside
  `[max(first, ps), limit - z - 2]`, the room for one version. When that too is empty for any entity, the plan is
  `FLX-3403`, naming `history(<emit>).parent.lifetime`, the number of such entities and the ranges of their parents'
  starts and last days. An empty `J` for the whole history is refused as it is without the key.
- *The room.* `V` is worked out as above, with `expected` each entity's `limit - a`, so the rank coupling reads the
  limit. Each count is then capped at `room - z - 1`, and the `L` versions above the caps go one at a time to the
  entities under their cap, in rounds: a round gives one to each entity still under its cap, in order of
  `room` descending and entity index ascending, until the `L` are placed or no entity is under its cap
  (the allotment `counts._capped` makes for a `one_to_one` relationship, with a cap for each entity). The `L'` that
  found none are the shortfall, and the layout holds `N - L'` rows: the emit is planned at them, so its plan, its
  rows and its verification count the rows it has, and `V` is always worked out from the declared `N`.
- *The forced entities.* An entity whose `pe` is at or before `until` is forced to end whatever its count: under
  `finalVersion` its final version starts the day before `pe` at the latest and carries `value`, under `closeLast` or
  with no `end` its last version closes the day before `pe` at the latest. With `f` forced entities and `n` as in
  the ended allocation (`E'` counting the forced entities too), the others end by
  `permute/2(K_end, E'', r) < n - f`, with `E''` the eligible entities that are not forced and `r` the rank among
  them, and when `f` is at least `n` every forced entity ends and no other does. Without a forced entity this is the
  ended allocation unchanged.

**The paths.** The counter of the `history` path is `(entity, 0, draw, attempt)` and of the `change` path
`(entity, version, draw, attempt)`, by section 2's ordinal parts.

| path | kind | positions |
|---|---|---|
| `("sim", sim_id, "gen", exposeId, "entities", relationship)` | layout key | entities per parent |
| `("sim", sim_id, "gen", exposeId, "versions")` | layout key | versions per entity |
| `("sim", sim_id, "gen", exposeId, "versions", "fit")` | permutation key | which entity takes which count a plan of the fit gives (section 8.4) |
| `("sim", sim_id, "gen", exposeId, "history", entity)` | stream, one ordinal | 0: the first start |
| `("sim", sim_id, "gen", exposeId, "change", entity, version)` | stream, two ordinals | 0 to 255: the length, 0 for one `uniform53`, 1 to 255 reserved; `256 + c`: tracked column `c`'s value |
| `("sim", sim_id, "gen", exposeId, "ended")` | permutation key | which entities end |
| `("sim", sim_id, "gen", exposeId, "reason")` | permutation key | which change moves which tracked column |
| `("sim", sim_id, "gen", exposeId, "lag", entity, version)` | stream, two ordinals | 0: an event's lag (section 8.5) |
| `("sim", sim_id, "gen", exposeId, "kind", k, p)` | permutation key | one kind's rows per pair in one period (section 8.5) |

The layout and permutation keys stay out of the seed-path ledger, as section 8.1's does.

**Section 12.** These paths are additive. Each shape has, at the place after `exposeId`, a literal that no other
shape has there (`entities`, `versions`, `history`, `change`, `ended` and `reason`, beside the existing `row`, `key`,
`pair`, `count` and `allocate`), so every address is new, and `fit` is a literal no other shape has after `versions`. They are read only for a bundle that declares `history`.
Nothing that exists moves: the first version's cells draw on the generator cell path as they always did, the other
versions' cells are never drawn, and the parent's foreign key draws nothing on its own stream. The vector file
`tests/vectors/kernel2-history-vectors.json` pins each path's key, counters and blocks, and the layouts, chains, fits,
ended entities and reasons of chosen entries.

### 8.5 Projected emits: snapshots, events and periodic rows (ADR 0027)

An emit that a `snapshots`, `events` or `periods` entry of the Simulation names (SEAM-FIDELITY-SPEC section 3) is
projected: its rows follow from the history of its entry's `of`, an emit that a `history` entry declares.

**Rows derived at plan time and recorded.** A projected emit declares no `rows`. At plan time its number of rows is
worked out from the plan alone, from the history's layouts, chains, ended entities and change reasons, and for
periods the tracked values and each period's allotments, none of which needs a cell. The plan document records it as
the emit's `rows`, with `rowsFrom: {of, projection}`, and it enters `planDigest` only, never an entry for `H`. `--scale F`
scales the history's `entities` and `rows`, and a projection's count follows from the scaled history and is not scaled
again. `--shard I/N` takes contiguous shares of the derived rows. Another emit may pick its parents in a snapshot
or an events emit, whose row count is known at plan time and does not change with the window; a relationship whose
parent is a periodic emit is `FLX-3403` in this version, since that parent's rows grow with the window and every pick
over them would move.

**A snapshot** has one row per entity of the history, in entity order. Each column holds the entity's last version's
final value, its rules included. With `ended: drop` the entities the history ended are left out, so the rows are `E`
less the ended count. A snapshot draws nothing and adds no path.

**Change events.** In entity order, each entity has a `c` event for its first version, a `u` event for each later
version, and a `d` event when the history ended it: under `finalVersion` the change into its final version is the
`d`, and under `closeLast` the close of its last version is. `on` keeps the listed ones. An event's instant is the
version's start, or for a `closeLast` `d` the last version's end. A `when` predicate over the version the event is
about keeps an event only where it is TRUE and reads nothing a cell draws.

**The lag.** The `date` column holds the instant plus a lag. The lag is one `uniform53` at position 0 of
`("sim", sim_id, "gen", exposeId, "lag", entity, version)`, drawn at the date column's unit from the entry's `lag`
histogram, whose edges are whole days, inside the interval from zero to `until` less the change's instant, as
EXPR-SPEC-2 section 6 draws a value inside an interval, and uniformly over that interval with one `bounded` at the
same position when no bin meets it. The `d` of a `closeLast` entity takes the version
ordinal one past its last version. Without `lag` the event is recorded at its change, and no event is dated after
the history's `until`.

**Before, after and other columns.** `before` holds the previous version's value, NULL on a `c`, and on the `d` of a
`closeLast` entity the last version's own value, the state that was deleted; `after` holds this version's value, NULL
on a `d`. A `before` column the event contract requires is `FLX-3403` when `on` keeps `c`, and an `after` column it
requires is `FLX-3403` when `on` keeps `d`, since those events write NULL there. So is, for a new plan, the event's own
key column, the one that holds the history's natural entity, under `before` when `on` keeps `c`, and under `after` when
`on` keeps `d`; a recorded plan with such an entry is run as it was made. An event column that names a column of the history's emit and has no mapping holds
the value of the version the event is about: the new version for a `c` or a `u`, the last version for a `d`. Every
other column is drawn on the generator cell path at its row.

**The periods.** Period `p` runs from `timeBounds.start`'s day plus `p` grains to the day `p + 1` grains on, for `p`
from 0 while it starts before `timeBounds.end`, the window's end excluded. Each period's first day is counted from
the window's start, never from the period before, and a month added to a day the month lacks lands on the month's
last day, as `ADD_MONTHS` does (EXPR-SPEC-3).

**The dates.** An entry's optional `dates` is a non-empty list of distinct DATE columns of the emit, not the period
column, a column of the history's emit, a column a kind overrides or a column that declares a range. Each is a cell
the entry sets, so a rule that sets it, or a column drawn given it, is refused as for the period column. Each row's cell in such a column is moved into
the days of its pair: the period `[b, e)` cut by the version's validity, `lo` its first day and `hi` its last, at
least `lo`. A day `d` inside stays, and any other becomes `lo + (d - lo) mod (hi - lo + 1)`; a NULL stays NULL, and no
draw is made. An entry without `dates` is read, hashed and generated as before.

**The pairs.** `match` says which versions a period holds: `overlap`, the default, every version valid at some instant
of the period; `end`, the version valid at the period's last instant inside the window; `start`, the version valid
at its first instant. An open version is valid up to the window's end, and an entity holds no period before its first
start or after a closed end. A held (version, period) is a pair.

**The per-period allotment.** A kind's `count` is a whole number of rows per pair, or `levels` with `levelWeights`.
Then in each period the `M` pairs the kind holds take `LRM(M, weights)` per level, keyed as section 8.1 keys classes,
and the pair of rank `r` among them, in row order, takes the level of slot `permute/2(K, M, r)`, the slots laid out
level by level. `K` is the key of `("sim", sim_id, "gen", exposeId, "kind", k, p)`, with `k` and `p` the kind's and
the period's positions written in decimal. A period's allotment reads no other period. A kind's `when` predicate over
the pair's version and the period column holds a pair's rows only where it is TRUE and reads nothing a cell draws.

**Order and count.** Rows run period by period, then entity, then version, then kind, then the kind's rows. The count
is the sum over periods, kinds and held pairs of the rows each takes, worked out in one pass over the versions, each
giving its first and last period, and the allotments of each period. A process that writes a slice finds its first
period by bisection over the periods' counts.

**The key.** A periodic emit's primary key, a whole-number column, is not laid out by section 8.1's key grid: row `i`
takes `lo + i`, with `lo` the low end of its declared range or first bin, one step per row and never a point spread
over the row count, so a longer window appends keys and keeps every earlier one. The check that the range holds the
rows stays. A primary key of another type, and a column under `allocation: exact`, which reads the row count, are
`FLX-3403` on a periodic emit. Every other emit's key is laid out as before.

**Section 12.** The `lag` and `kind` paths are additive: each is a literal no other shape has at the place after
`exposeId`, beside section 8.4's, so its address is new. They are read only for a bundle that declares `events` or
`periods`, and nothing that exists moves. A snapshot draws nothing. A projected emit's own cells draw on the generator
cell path at its rows, as any emit's do.

A lifetime, a date within a linked row's lifetime, a hidden column and a hidden table (the `lifetimes` and `within` keys,
an emit's `hiddenColumns` and `hidden`; SEAM-FIDELITY-SPEC §2) are generated under `0.2.0` only; kernel `0.1.0` refuses
each key with `FLX-3105`, naming the kernel.

### 8.6 The copula (ADR 0035)

A bundle that declares `fidelity.copula` (SEAM-FIDELITY-SPEC.md section 2) draws its columns together. The
declaration is read under kernel `0.2.0` only. The plan builds the matrix once, in `decimal`, and every row draws
its `q` columns from one stream.

**The path.**

```text
("sim", sim_id, "gen", exposeId, "copula", row)
```

It is a stream with one ordinal, the row: its key label leaves the row out, and the counter is `(row, 0, d, 0)`
(section 2). Draw `d`, for `d` from `0` to `q - 1`, is the column at position `d` of the declaration's `columns`,
and takes one word. Like the cell path, the path stays out of the seed-path ledger.

**The plan, in `decimal` at 50 digits, rounding half to even.** Each step runs in a local context, so no setting
of the caller moves a digit.

1. The latent correlation of a declared value is `r = sin(pi * tau / 2)` for `kendall` and
   `r = 2 * sin(pi * rho / 6)` for `spearman`. `pi` is `rng._pi` at 60 digits. The sine is its Taylor series
   summed at 60 digits, then rounded to 50: the first term, the argument, is always added; a later term is
   added only when its magnitude is at least `10^-55`, and the series stops at the first term below that, which
   is not added. The argument lies in `[-pi/2, pi/2]`, so no reduction is needed.
2. `R` has a unit diagonal and `r` off it, in the order of `columns`. A pair that is not listed has `r = 0`.
3. `R` passes when every pivot of its LDLᵀ factorisation, without pivoting and in the order of `columns`, is at
   least `10^-6`.
4. `alpha` is `0` when `R` passes. Otherwise `R` is shrunk towards the identity, `R(alpha) = (1 - alpha) R +
   alpha I`, with `alpha` from 40 steps of bisection on `[0, 1]`: `lo = 0`, `hi = 1`; the midpoint becomes `hi`
   when `R(mid)` passes and `lo` when it does not; `alpha = hi`. Each pivot of `R(alpha)` is concave in `alpha`
   and is 1 at `alpha = 1`, so the values of `alpha` that pass form an interval that ends at 1, and the
   bisection finds its start. The identity passes, so the repair never refuses.
5. `L` is the Cholesky factor of `R(alpha)`: each entry is the unit LDLᵀ factor's entry times the square root of
   its column's pivot, at 50 digits, then rounded once to binary64. An entry whose rounded binary64 magnitude is
   below `2^-900` is zero, so that no product of the draw below is subnormal (section 5.1).

The emit's entry of the plan document gains `copula: { "alpha", "factor" }`, only when the emit declares a
copula, so it enters `planDigest` there and nowhere else. `alpha` is canonical decimal text. `factor` is the
sha256 of the binary64 words of the lower triangle of `L`, diagonal included, in row-major order (row `i` holds
entries `0 .. i`), each word as the big-endian IEEE 754 bytes of the entry.

**The draw, in binary64** (section 5.1's arithmetic: one IEEE operation per step, no fused multiply-add, no
reassociation).

```text
u_d = (2 * (w0 >> 12) + 1) * 2^-53         w0 of the block of draw d at attempt 0; exact, strictly inside (0, 1)
z_d = Φ⁻¹(u_d)                             section 5.2
x_i = ((L[i][0] * z_0 + L[i][1] * z_1) + ...) + L[i][i] * z_i     left to right
```

For column `i`, with bins `b = 1 .. B`, shares `p_b` (its `binWeights`, normalised) and cumulative shares
`c_b = p_1 + ... + p_b` (`c_0 = 0`), all exact, and `w_b` grid values in bin `b`, numbered `0 .. w_b - 1` in the
order the histogram's own draw counts them: `F(b, j) = c_(b-1) + p_b * j / w_b`, an exact fraction;
`binary64(F)` rounds the fraction once to the nearest binary64, ties to even;
`t(F) = Φ⁻¹(binary64(F))` for `F <= 1/2` and `t(F) = -Φ⁻¹(binary64(1 - F))` for `F > 1/2`, so an upper tail keeps
its digits; a binary64 argument below `2^-1022` gives `-∞` or `+∞` of the sign of the tail. With `x = x_i`:

```text
lo = 0, hi = Bp                           Bp the last bin of positive weight
while hi - lo > 1:  mid = (lo + hi) // 2;  if t(c_mid) <= x: lo = mid  else: hi = mid
b = lo + 1                                the bin, of 1 .. B
lo = 0, hi = w_b
while hi - lo > 1:  mid = (lo + hi) // 2;  if t(F(b, mid)) <= x: lo = mid  else: hi = mid
the value is grid value lo of bin b       of 0 .. w_b - 1
```

Starting `hi` at the last bin of positive weight, and not at `B`, makes a bin of weight zero never chosen: for
every finite `x` the thresholds beyond it are `+∞` and give the same result as a bisection from `B`, and
`x = +∞` cannot select a trailing bin of weight zero. The value is uniform over its bin's grid values given its
bin, its margin is its histogram's, and the copula holds across bins and inside them. The path draws nothing
else. A copula column's own cell path draws only its NULL draw, at index 0, when it declares a `nullFraction`.
An implementation may tabulate thresholds; the bisections define the result.

**The column path.** Kernel `0.2.0`'s column path makes the same operations one array at a time: one
multiplication and one addition per term, looping over the terms, with no matrix product and no reduction that
could reorder a sum, and the same probes per row, so it equals the per-row path bit for bit, thresholds that tie
or are infinite included. A row's values depend on its ordinal alone, so `--jobs 1` and `--jobs 4` give the same
digests, the shards of `--shard I/N` concatenate to the whole run, and `--scale` changes only the number of rows.

### 8.7 Association tables (ADR 0039)

An emit that an `associations` entry names, `{emit, relationships: [a, b], distinct}`, puts both relationships on
the counted layout and pairs them. All arithmetic is on exact integers; `E` is the emit's rows, `P_a` and `P_b` the
two parents' rows.

1. **Degrees.** `d_a` is section 8.1's layout of `E` child rows over `P_a` parents under the key of the `count` path of
   `a` and the shape of `a`'s `counts` entry (none: every rank weighs 1), with its `minChildren`; `d_b` likewise. Both
   sum to `E`.
2. **Caps** (`distinct` only; `E > P_a * P_b` is `FLX-3403`). Each `d_a[p]` above `P_b` is cut to `P_b`; the excess
   `X` goes, in rounds, to the parents under the cap: weights `w_p = d_a[p]` for a parent under it and `0` otherwise
   (every parent under it weighs 1 when they all weigh 0), `floor(X * w_p / W)` each and the `X - sum` parents with the
   largest remainders one more, a tie to the lower row, each gain cut to the parent's room, until none is left. Then
   `d_b` against `P_a` the same way.
3. **Gale-Ryser** (`distinct` only). With `b` the second side sorted in decreasing order, the gap is
   `max(0, max_k (b_1 + ... + b_k - sum_p min(d_a[p], k)))` over `k = 1 .. P_b`. While the gap `g` is above 0, `g` moves
   are made, each taking a row from the first parent of most rows of `d_b` (the lowest row among equals) to the first
   parent of fewest, and the gap is taken again.
4. **Pairs.** `o_a`, `o_b` are the offsets (the sum of the counts before each parent). Row `r`'s first-side parent is
   the `p` with `o_a[p] <= r < o_a[p] + d_a[p]`, and its second-side parent the last `q` with `o_b[q] <= s`,
   `s = permute/2(K, E, r)`, `K` the key of the path `("sim", sim_id, "gen", exposeId, "associate", a, b, "stubs")`:
   `sha256("flux-seed/2" NUL root NUL key_label(path))`, as section 8.1 derives a count key.
5. **Repair** (`distinct` only). A row is *repeated* when an earlier row holds its pair; the pairs held so at the start
   are the *repeated pairs*. The switches run in rounds `t = 0 .. 63`: round `t` takes every repeated row `r` still
   waiting, in row order, and its partner `s = permute/2(K', E, (64 r + t) mod E)` with `K'` the key of the path
   ending `"switches"`. With `(a, b)` and `(a', b')` the two rows' pairs, the switch is made when `s` is not a
   repeated row still waiting, `a != a'`, `b != b'`, `(a', b')` is no repeated pair, and neither `(a, b')` nor
   `(a', b)` is held: the rows become `(a, b')` and `(a', b)`, and `r` stops waiting. The rows still waiting are then
   placed: their second-side parents form a multiset of stubs; their first-side parents, most waiting rows first (the
   lower row on a tie), each take, for their rows in row order, the parents of the stubs left that they do not pair
   with, most stubs first (the lower row on a tie). When a parent finds fewer such stubs than rows, every row's
   second-side parent is laid out again and no switch or placement is kept: first-side parents in decreasing order of
   `d_a` (the lower row on a tie) each take the `d_a[p]` second-side parents with the most stubs left, a tie going to
   the lower rank `(sigma(q) + tau(p)) mod P_b` with `sigma(q) = permute/2(K, P_b, q)` and
   `tau(p) = permute/2(K, P_a, p)`, held by its rows in ascending order of that rank. The keyed ties give parents of
   as many rows different second-side parents, so a dense table holds no block pattern.

With `distinct: false` steps 2, 3 and 5 are skipped and a row's parents are a function of its index alone. The repair
reads every row: the process that starts a run's worker pool works it out once and hands it to every worker, and a
process that writes the emit without a pool works it out itself, so `--jobs`, chunking and `--shard` keep the bytes.
The `associate` path is a key only, with no draw.

**The distance.** A side's distance from its shape is the total variation distance between its parents counted into
the shape's classes and the classes' weights. A count that no class holds (below the first, above the last, between
two levels) is a mass of its own whose weight is 0, so it adds its whole share to the distance.

**Section 12.** The `associate` path is additive: the literal `associate` stands after `exposeId` where no other shape
has it, only a bundle that declares `associations` reads it, nothing that exists moves, and
`tests/vectors/kernel2-association-vectors.json` holds its keys and five layouts.

### 8.8 Continuation of one history past its horizon (ADR 0043)

A living clone runs a history on past its `until`, the horizon `G`, the instant of `until` in the chain's unit (a whole
day for DATE columns, a millisecond for TIMESTAMP columns). Genesis is the run of the bundle as section 8.4 lays it
out, every record at or before `G`. This section states how each entity goes on after `G`. Every draw is addressed by
an entity and a version, never by a tick, a window or `spec.timeBounds.end`, so the steps an entity takes are the same
however the time after `G` is cut. Nothing here moves a draw of section 8.4 or 8.5.

**The rules** are module facts (ADR 0018), under `extensions["com.agentics.flux/1"].continuation.histories`, one entry
per continued history's emit: an optional `dwell`, a duration as a lifetime declares one (ADR 0025 section 3: a
histogram, an exponential with a `mean` and an optional `open` share, or a family by the level of a column the
history tracks), an optional `end` hazard per year, one decimal or one per level of a tracked column with an
`otherwise`, and an optional `arrivals` rate, the new entities below. A year is the Gregorian year of 365.2425 days. An `end` hazard needs the history's `end` entry. The block
is outside `H`: genesis is planned from the bundle without it, so every genesis byte is that bundle's. A family's
`given` and a hazard's `given` are tracked columns of the history, and a hazard of ending or an exponential mean whose
rate, in the chain's unit, is outside section 5.4's bounds is `FLX-5021`, refused when the continuation is built and
before any draw.

**The state at `G`** is genesis's, and draws nothing. An ended entity does not go on. Every other entity has an open
last version `j0`, its count less one, with start `s0` before `G`, so its age `A = G - s0` is at least one unit, and the
tracked levels section 8.4 gave it.

**The path.** `("sim", sim_id, "gen", exposeId, "continue", entity, version)`, two ordinals, counter
`(entity, version, draw, attempt)`. Every draw is one `uniform53` at the position below, at attempt 0.

| position | read for | what |
|---|---|---|
| 0 | version `j0` | its whole length given its age |
| 1 | each version `j > j0`, and version 0 of a new entity | its length |
| 2 | each version `j > j0`, with two or more reason classes | the reason of the change into `j` |
| 3 | each version `j >= j0`, and each of a new entity, whose level's hazard is above 0 | its end draw |
| `256 + c` | each version `j > j0` whose reason is tracked column `c` | `c`'s next level |

An events emit of the history has a path of the same shape under its own `exposeId`, whose position 0 is the lag of
the event about version `j`. A `closeLast` `d` takes ordinal `j + 1`, one past the last version, as section 8.5's
`lag` path does.

**The dwell** of a version is the rule's `dwell` given the version's level of `given`, or the history's own `length`,
read as section 8.4 reads it, when the rule declares none or its family has no member for the level. A length is a
whole number of units of at least one.

**The version open at `G`.** With `u` at position 0 of `(entity, j0)`:

- under `length`, `L` is the value `u` picks in the part of `length` inside `[A + 1, 2^62]`, read as section 8.4 reads
  the part of `start` inside an interval; when no bin meets that part, `L = A + d`, with `d` the length `u` picks in
  the whole of `length` (an uncut draw past the last edge);
- under a histogram dwell, `L` is that dwell cut to `[A + 1, 2^62]` as ADR 0024 cuts an offset, its `open` weight kept
  whole, when a bin of weight above zero has a value inside that interval; when none does, whatever its `open` weight,
  `L = A + max(1, d)`, with `d` the uncut draw over the whole dwell, its `open` weight included, so a version older than
  every bin leaves its `open` share as declared;
- an exponential dwell has no memory: `L = A + max(1, d)`, `d` its draw, its `open` share read as declared.

The next change is at `G + (L - A)`. A dwell that draws no end (an `open` share, or an `open` weight) leaves the
version open with no change.

**Limits of these draws.** An exponential dwell's `open` share is read as declared for a version of any age. The exact
share of a version already `A` old is `p / (p + (1 - p) e^(-A/m))` for a share `p` and a mean `m`, which is not drawn:
the ages at `G` come from the chain's layout, not from the dwell's law, so conditioning on them would give the share a
meaning genesis does not have. `A + max(1, d)` puts the mass of `d` below 2 at 1. Genesis compresses a chain into the
room before `G` and cuts a lag to it, so the window just after `G` shows longer lengths than the window before it and
a dip in records; ADR 0043 section 8 reports this seam.

**Later versions.** Version `j > j0` starts at the instant its predecessor changes:

- *Reason.* The classes and weights are section 8.4's (the tracked columns' `reasons` weights times `1 - s`, and the
  untracked class at place `k` with weight `s`), keyed by their places written in decimal with leading zeros to one
  width. With two or more, one `categorical` at position 2 picks the class; with one, it is the reason, and nothing is
  drawn. An untracked change moves no tracked column and keeps every column but the validity window.
- *Value.* A tracked class `c` moves its column from its level by one `categorical` over that level's row of
  `transitions`, at position `256 + c`. The other columns carry.
- *Length.* The version's dwell given its own level, at position 1.

**Ends.** For version `j >= j0` whose level's hazard `h` is above 0, the rate is `h` per 365.2425 days in the chain's
unit, rounded to binary64 once within section 5.4's bounds, and `T = max(1, x)`, with `x` section 5.4's exponential at
position 3 in units of scale 0. The entity ends at `t + T`, where `t` is `G` for `j0` and the version's start
otherwise, when that is at or before the version's change: an end at the instant of a change wins. Under `closeLast`
the version closes at the end, or the day before it under `dayBefore`; under `finalVersion` a final version starts at
the end, carries `value` in `column` and stays open. A closed version ends where section 8.4 ends one: at the next
start under `nextStart`, the day before under `dayBefore`.

**New entities.** A rule with `arrivals` lets entities come after `G`. It holds `perDay`, a decimal string of 0 or
more, and optionally `month`, `dayOfWeek` and `hourOfWeek`, the factors of a `rates` entry with that entry's rules
(EXPR-SPEC-2 section 7; `hourOfWeek` for a TIMESTAMP chain only). The rate at a unit `t` of the chain is `r(t) = perDay * f(t)`
entities a day, `f(t)` the product of the given factors' weights at `t`, read in UTC, a DATE as its day; so `perDay` is the rate
where every weight is 1. Entities come as a Poisson process at that rate, drawn by thinning numbered candidates:

- *The path.* `("sim", sim_id, "gen", exposeId, "arrive", candidate)`, `exposeId` the history's own emit and never an
  events emit's, one ordinal, counter `(candidate, 0, draw, attempt)`. Every draw is one `uniform53` at the position below, at
  attempt 0. Positions 3 to 255 are kept for later use, and nothing reads them.

  | position | read for | what |
  |---|---|---|
  | 0 | every candidate | its gap to the candidate before |
  | 1 | every candidate | its thinning test |
  | 2 | any candidate of a history with a `parent` | the entity whose parent it takes |
  | `256 + c` | any candidate | the first level of tracked column `c` |

  What a candidate would be does not depend on whether it is kept, so an implementation may draw positions 2 and `256 + c` for
  the kept ones alone.

- *The envelope* is `R = perDay * F * M` candidates a day, an exact rational. `F` is the product of each given factor's
  own largest weight, whether or not those weights ever fall on one instant: it is not the largest `f(t)` that occurs.
  `M` is the largest multiplier the Simulation allows for the rate: the high end of `times` of its `spec.clone.open`
  key `<exposeId>.arrivals.perDay`, which is at least 1 since `times` holds 1, and 1 when there is no such key. A larger `F` or `M` gives other candidates, so
  `M` must be stated: a bound on that key with no `times` (`klPerWindow` alone names no largest multiplier), one that
  cannot be read, and one with a `by`, an empty one included, are refused (`FLX-3403`, naming the emit and the key).
  So is any other key at or under `<exposeId>.arrivals`, and the key written twice: keys are compared in NFC.
  `klPerWindow` beside `times` changes nothing here. A rule with no `arrivals` reads none of these keys.
- *Candidate `m`*, from 0, comes `d_m = g_0 + ... + g_m` milliseconds after the instant `G`, with `g = max(1, x)` for `x`
  section 5.4's exponential at scale 0 with rate `R / 86,400,000`, rounded to binary64 once. The sum is of integers.
  It starts at the first unit of the chain at or after that instant: `G + d_m` for a TIMESTAMP chain, and the day
  `G + ceil(d_m / 86,400,000)` for a DATE chain. So none starts on or before `G`.
- *It is kept* when `a * R < r(t) * 2^53`, `a` the `uniform53` at position 1 and `t` its start, compared exactly. A candidate
  that is kept is entity `E + m`, `E` the entities genesis laid out; the number of one that is not kept is never used.
  With `perDay` 0 there is no candidate and nothing is drawn. No entry changes this rate yet. One that multiplies it by
  `k`, from 0 to `M`, is to keep a candidate when `a * R < k * r(t) * 2^53`: the candidates stay, and the choice among them
  moves. A `k` above `M` is never applied.

The bias of whole milliseconds: with `q = R / 86,400,000`, the mean of `max(1, round(x))` is
`1 + e^(-3q/2) / (1 - e^(-q))`, so the rate is low by the share `11 q^2 / 24` to leading order: `6.1e-5` at the largest `R`,
`10^6`, and `6.1e-11` at 1,000 a day.

A new entity's first version is version 0. It starts at `t`, takes for each tracked column the level a `categorical`
picks at position `256 + c` from the column's initial weights (section 8.4), and then lives as a later version does: its
length is at position 1 of `(E + m, 0)`'s `continue` path and its end draw at position 3, counted from `t`. Position
0 is not read. Its row is row `N + m` of the history's emit, `N` the emit's genesis rows, which no genesis row and no
other draw reads:

- the natural key is the value the key's own layout gives place `E + m`: an identifier's `permute/2` image, or `E + m + 1`;
- the parent, for `b` the `uniform53` at position 2, is the parent row of genesis entity `floor(b * E / 2^53)`, an integer
  division over all `E` of them, ended ones included. So each parent keeps, in expectation, the share of entities genesis gave
  it, and a parent genesis gave none gets none. The `parent` entry's `children` and `minChildren` lay out genesis and
  bound nothing after it;
- the activation, if the history names one, is `t`, and the end is open;
- every other column is drawn as a carried column is on a genesis entity's first version row, that row being `N + m`, and
  the emit's rules then run over it. Whatever is addressed by a row takes `N + m`: a cell, the pick of a foreign key, a
  copula, a rule's own stream and the NULL draws of a dependency. Later versions carry the row.

Its first event is a `c` about version 0, of instant `t`, with `before` NULL, its lag at version 0; `on` keeps or drops it
as any other. No draw reads a tick, so the entities are the same however the time after `G` is cut.

A history with `arrivals` is refused (`FLX-3403`, naming the emit and the column) when its natural key is not one column, or
not one a continued key may be (**Keys**, below); when a generator plugin or a `conditions` group sets a column of its
emit; when its parent's foreign key declares a `nullFraction`; when the emit has another key than its surrogate and
its natural one, a parent it is `one_to_one` with, a foreign key whose pick is not `declared`, `uniform` or `weighted`, a column drawn given one the
history sets or given a column of its parent, a copula over a column the history sets, a conditional link, or an as-of
link beside a rule of its own; and when a rule of the emit reads another row, the surrogate key or `spec.timeBounds.end`. So is an `R` above `10^6`. An `R` outside section 5.4's
bounds is `FLX-5021`, and a tick that expects more than `10^6` candidates is `FLX-3406`. The surrogate key is not drawn
at row `N + m`, and a continued events emit does not carry it: the rows the history's own emit adds are numbered `N + p`
by their place among its inserts (**Deltas** and **Keys**, below), which is another number than `N + m`.

**Events.** Each change after `G` is a `u` about its new version, and an end is a `d`, about the last version under
`closeLast` and the final version under `finalVersion`. `on` and `when` keep events as section 8.5 says. The lag is
section 8.5's `lag` read over `[0, 2^62]`, uncut, at position 0 of the events emit's path, and none when the entry has
no `lag`. The change's instant `i_k` is converted to the date column's unit as the generator converts an instant: an
instant of the same type is itself, a DATE instant is its midnight in a TIMESTAMP column and a TIMESTAMP instant is its
day in a DATE column. Record times run `r_k = max(i_k + lag_k, r_(k-1))` over the events a stream keeps for an entity,
with `r_0 = G+`, the first unit after `G` in the date column's unit (`G` converted the same way, plus one). A record
therefore falls after the horizon and never before the entity's previous one: with no lag, a `closeLast` `d` under
`dayBefore` whose end is one day after `G` has instant `G` and records on `G+`, and, with no lag, a change on `G`'s day
in a TIMESTAMP chain under a DATE column records on the day after. Records go by record time, entity, version, then
`c`, `u`, `d`.

**A cursor** holds what is read to give an entity's next step: its version, its levels, the instant its end draw counts
from, the instant it next changes (or none), whether it has ended and, for a new entity whose first step is still to come,
that it is arriving; for events it also holds the record time the
next event is held to. A step is a function of the rules and the cursor alone, so a cursor saved after any step and read
back gives the steps and the events of one uninterrupted run. The cursor document carries no identity of the
continuation's seed, so the checkpoint that stores it binds it to that; it carries `block`, the digest of the
continuation block it was written under. Its entity and every instant (`origin`, `changeAt`, and an events cursor's
`record`) are decimal strings, a JSON number above `2^53` not being read back exactly (RFC 7493 section 2.2); the
other counters are integers. A cursor is read back only when the entity and each instant are canonical decimals below
`2^64` (no sign, no leading zero, no space), `version` is at least 0, `origin` is at least `G`, `changeAt` is after
`origin`, `arriving` is absent or true, and then `version` is 0, `ended` false and `changeAt` null, there is one level for each tracked column, `record` is at least `G+` and `block` is the digest in use;
anything else is refused naming the field. A step of the events goes to a given
instant, in the chain's unit: it takes the entity's changes only while the next one starts at or before it, and gives
the next event the stream keeps, or none with the cursor where it stopped when the next change starts after the
instant, there is none or the entity ended. A change whose event `on` or `when` leaves out is taken and
drops, so a stream that keeps no event still returns. Resumed from the cursor it returned with a later instant, a
stream gives the events of one step to the later instant.

**Deltas.** An events emit appends its events. The history's own emit is a versions table, upserted by its version
key: a new entity inserts its version 0; a change into `j` closes version `j - 1` at its end and inserts `j`; a `closeLast` end closes the last version;
a `finalVersion` end closes it and inserts the final version, setting the end entry's `column` to its `value` on it,
whether or not that column is tracked. A close changes a row that exists and takes no place. The rows the history's own
emit adds are its inserts, and they go by start, entity, then version, at the instant of the change with no lag, so
`N + p` is defined for the history's own key. A snapshot is upserted by entity and deleted on a `d`; it is refused for
a continued history in this version.

**Keys.** A continued row of a stream is row `N + p`, where `N` is the stream's genesis rows and `p` the row's place
among its continued rows in record order. A continued emit's primary key is the natural entity's columns and the
start, or one STRING or uuid identifier column, whose row `N + p` takes the identifier `permute/2` gives that row
(its own space, a bijection, so no continued key meets a genesis key, and only an identifier laid out by `permute/2`
is continued), or one INT column with neither a declared range nor bins, whose key layout puts row `i` at `i + 1`,
from 1, so row `N + p` takes `N + p + 1`. Every other primary key is `FLX-3403`, a key spread over a declared range
among them. A row past an identifier's space, or past the INT ceiling `2^63 - 1`, is refused. Every other column of an
events emit's continued row is drawn on the generator's cell path at row `N + p`, as a genesis row's is. On the history's own emit
`N + p` is only the place its keys take, the surrogate key and every other column the contract keeps unique, each by the
rule above for its own layout: no cell is read there, and the cell rows from `N` on are the candidates'
`N + m` for new entities, whose cells later versions carry. A column whose draw reads
`N` is refused where the rules are compiled, which `plan` runs (`FLX-3403`, naming the emit and the column): a column under
`allocation: exact`, a column a generator plugin makes, and a rule that holds a window over siblings.

**The reach** is the least declared range end of the history's validity columns and of each events emit's change and
record columns, held in milliseconds, a DATE end covering its whole day. A step, in its chain's unit, and a record, in
its date column's unit, are compared to it in milliseconds, a day as its midnight, so no instant is cut to another
unit's. ADR 0017 section 11 is relaxed for continued emits: their date ranges may pass `spec.timeBounds.end`. A change
or a record past the reach is refused. How far a continuation goes is the reach or the key room, whichever comes
first: the room is `space - N` rows for an identifier, `2^63 - 1 - N` for an INT key and none for the version key, in
rows per stream. With dates as records under a TIMESTAMP chain, a record is a whole day and a call takes steps to the end
of the day its tick ends in, so a clone stops at the last tick whose whole-day window ends by the reach: it can stop up
to one day before the reach. An explicit stop (`--ticks` or `--to`) past that tick is refused up front (`FLX-3403`),
naming the last tick that can be written.

**Refused in this version** (`FLX-3403`, naming the emit): `parent.lifetime: true`, a parent that is itself a history,
`snapshots` and `periods` of the continued history, a column of its emit under `allocation: exact`, a `within` entry
with `exposure: true` on it, an events emit whose `lag` has no bin of weight above zero, two events emits whose names are
equal once case is folded (they would share one directory on a case-insensitive filesystem), and a primary key the
paragraph above does not admit. A `derive` or `when` on a continued emit whose value holds a window over a row's
siblings (EXPR-SPEC-2 section 5) is refused: its partition is the whole expose, so a continued row would move a genesis
row's value. A rule that reads `spec.timeBounds.end` is refused where the rules
are compiled, which is `plan`: a `within` entry and a period read the window, and a lifetime's duration is refused
because it may read the window's end, which it does under `endPastWindow: open`, where an end past the window is NULL.
That is the one check of the block, which the clone driver runs again before it generates a stream, so
what `plan` accepts a clone runs. A rate outside section 5.4's bounds is
`FLX-5021`. An events emit that is continued also refuses, naming the emit and the column: a column that is, or maps
through `before` or `after` to, the history's validity start, its validity end or its primary key (its surrogate
key), since such a column has no value until the version closes and a step of the continuation gives no version that
has closed; and a plain `when`, which reads row values that the continuation does not draw before it keeps an event
(`on` is read as before). `plan` and the start of a clone also refuse (`FLX-3403`, naming the emit and the column) another
unique column of the history that the **Keys** paragraph gives no value past row `N`, and an events emit that reads one it
does. A unique column the history sets itself is laid out by no key and is not refused: its validity start and end, its
natural key and the columns of a relationship, which every version of an entity shares. A clone that is resumed is not held
to this, and its export is.

**The clone's stream.** A continued stream's NDJSON carries no tombstone after a `d`: the row of a `d` is the
event, and a sink that needs a tombstone adds it. A column of an events emit that has no `before`, `after`, `op`,
`at`, `date` or `type` role and shares the name of a column of the history's emit holds the history's value of the
version the event is about, as a genesis row does (section 8.5); a continued row takes the same value. Until the
specification reads a clone block, the `clone` member of the clone's identity is the digest of the continuation
block. A signal (`SIGINT` or `SIGTERM`) ends the tick in hand and commits it, even when its wall time is not yet due,
so a paused clone is at a tick boundary. No row depends on the tick size, the pace or a pause, but the head does depend on
the tick size, through where the leaves cut, so a replay is given the tick the clone was made with. A clone's record that its
recomputation does not give (a head, a leaf or a run digest) is `FLX-3407`, naming the tick and the two digests; a
clone directory that cannot be used (a lock held, a directory that is not empty at a start, a link, a segment or
manifest that changed, a source that is missing or moved, or a bundle that gives another clone) is `FLX-3408`.

**Checkpoints.** A clone keeps checkpoints in an artefact store at `checkpoints/` (ADR 0040), committed by
`checkpoints.json`, which lists each kept checkpoint's tick, the head at that tick and its header's descriptor,
genesis first. The header is `flux-clone-checkpoint/1` (RFC-11's record): `arrivalCursor` counts the candidates for new entities, kept or not, whose `G + d_m` is at or before the tick's end, over every continued history an events emit reads, so it is 0 without `arrivals` and at genesis; a resume draws the gaps again and refuses another number; `entries` and `outcomes` count what the
clone's entries log and outcome index held by the tick, and a resume refuses a clone whose log or index holds fewer; `body` cites the gzip NDJSON body; `plain` states the body's
plain size and digest; `rows` is the rows each stream has placed; `treeEdge` the compact right edge of the tree at the
tick. The body has one canonical line per stream and entity, sorted by stream then entity: `{"cursor", "entity",
"pending", "stream"}`, the cursor that of section 8.8's events, bound to the continuation block. When an event waits
past the tick on its lag, `pending` is true and the cursor is the one the event was taken from; a resume takes it
again from that cursor with the tick's own lookahead, which gives the same event, the same cursor after it and the
same steps counted, and refuses when no event waits past the tick. The entities it names are those genesis left open and
the new ones that start by the tick's lookahead, which a resume draws again; an arriving cursor is the one the draws give
and has an event waiting, and any other cursor of a new entity has an `origin` at or after its start. The current version's final row is not held: it is
the genesis row of the entity's last version. A resume reads the latest kept checkpoint; one of another format is
passed over for an older one, and any other that does not hold (a blob that fails its read, a stated plain size above
1 GiB, a header of another kernel, clone or plan, a tree edge whose root is not the receipt's head and the recorded
leaves' head, rows other than the segments', a cursor that is not its stream's) is `FLX-3409`, naming the tick and the
check. `resume --from genesis` reads none: once every committed tick is regenerated and checked it removes the receipt
and the store's blobs and writes a genesis checkpoint, as a resume of a clone with no receipt does. A body that would
pass 1 GiB turns checkpoints off for the run, which says so.

**The step cap** (`FLX-3406`). A call that brings one entity's steps or events up to an instant is a tick, and one
entity takes at most `4096` steps in a tick. A call that takes a 4097th is refused, naming the history's emit, the
entity and the instant it went through, and nothing that depends on the records past it. The call is the iterator of
`continue_entity`, a read of `StepCursor.through` or a step of `advance_events` (a change `on` or `when` leaves out is
a step taken), each with a `max_steps` that defaults to the cap. A driver that knows its tick length also checks it
before any draw: a dwell whose mean, or a `length` whose mean, in the chain's unit and at least one unit, gives
`window / mean > 4096` expected steps is refused, where the window is the span a call reaches past the tick before it: the tick,
or the tick widened to whole days when the chain is a TIMESTAMP and the records are dates, since a call takes steps to
the end of the day its tick ends in. The first call runs from `G` to that day's end, so from an unaligned `G` the window
is up to a day more than the tick; a DATE chain counts whole days, one more under `dayBefore` on the first call. An event a lag holds past its tick keeps its entity's later steps for the tick its record falls in, so that tick can count more than the window; the cap in the call, not this check, bounds it. The
refusal names the window it checked and advises a shorter tick only when one can help. The mean of an exponential dwell is its `mean`, a histogram dwell's the
mean of its bins taken at the middle of the units each holds, weighted, with its `open` weight at the lower edge of
the last bin, and a `length`'s that of its table; every member of a dwell family is checked, and the `length` where
the rule declares no dwell or a level of the family's column has none. The cap moves no draw.
An entry that multiplies the rate of the dwell is held to the cap when it is proposed. With `m` the multiplier and `mean`
the shortest mean of the dwells its group can take, it is refused when `m > 1` and `b / least + a * max(m / mean, 1 / least) > 3615`
for a stretch one call can read: `b` units before the entry holds and `a` units after. `least` is the shortest mean of any
dwell of the rule, or of the `length` where a level takes it, and at least one unit: an entity can move through any level in
one stretch, so the fastest rate it can meet bounds its steps. The stretches are the widest call of a later tick (`b = 0`), which is the tick plus the longest lag of the events, in whole days
when the chain or the records are dates, since an event that waits holds its entity's later steps back; and, for an entry given by the first tick that
reaches `G+`, all from `G` to the end that call reads to. A stretch of at most `4096` units is never past the cap. `3615` is
the largest whole `n` with `n + 8 * sqrt(n) <= 4096`: steps come at random, and that leaves eight standard deviations of a
Poisson count. Two entries that change no dwell are held to it as well: a multiplier below 1 on the hazard of ending, and a row
of `transitions` that is not the bundle's own (each share rounded up or down to a whole millionth, where one state of the largest share may give up a millionth for each state whose share is under one, since a row gives that state a whole one). Each is refused when
`(b + a) / least > 3615` for a stretch, or when a multiplier in force on the dwell is one this rule refuses at the tick it was given for, since the entity
may then stay in the shortest dwell for the whole stretch. A row of a column that no dwell, no hazard and no `by` of another open parameter
reads is not refused, and neither is a value in force for its group the tick before. A stored log is not held to this rule when it is read or made again.

**Section 12.** The `arrive` path is additive: the literal `arrive` stands after `exposeId` where no other shape has it,
only a rule that declares `arrivals` reads it, nothing that exists moves, and `tests/vectors/kernel2-arrival-vectors.json` holds
its key label, key, counters, blocks and the first candidates of four rates. The rows from `N` on of a history's emit are
read on the cell path by such a rule alone. The `continue` path is additive: the literal `continue` stands after `exposeId` where no other shape has
it, only a bundle that declares `continuation` reads it, nothing that exists moves (genesis is planned without the
block), and `tests/vectors/kernel2-continuation-vectors.json` holds its keys, counters, blocks and chosen entities'
steps, lags and record times.

## 9. What stays as KERNEL-SPEC states it

Canonicalisation and digests (§2), the path table and `seedTreeDigest` (§3), the Largest Remainder Method (§5),
temperature dials (§6, their `bernoulli` as section 4 above), the clock and scheduler (§7), the emit stream and
`outputDigest` (§8), keys from the contract (§8.1), value rendering (§9: every draw reaches a row as a decimal or an
integer, never as binary64), the trace and the run digest (§10), `inputDigest` and `planDigest` (§11), fixed-point
statistics (§12) and the error-code ranges (§13).

## 10. The broken kernels (KERNEL-SPEC §14 under `0.2.0`)

The six of §14 hold, and three more must fail the property suite: a kernel that gives two draws of a path one
counter; a transform that fuses a multiply and an add; a key label that keeps a path's ordinals, which gives every row
of a column a key of its own.

## 11. The vector files

| File | What it pins |
|---|---|
| `tests/vectors/kernel2-streams-vectors.json` | Philox4x64-10 blocks, Random123's three among them; the run root; the key label, ordinals, key, counters and blocks of a path of every canonical shape and of a generator cell; `bounded` with every attempt's word, rejections included; `bernoulli`, `categorical` and `permutation`; `poisson` at thresholds spread over each table; `permute/2` images with the `flux-key/2` label parts of their key; generated and seed-tree identifiers; a generator plugin's seed (section 6.3); `uniform` foreign-key picks at draw index 0 and 1. |
| `tests/vectors/kernel2-streams-vectors.json`, `formattedIdentifiers` | Section 6.4's formatted identifiers: the rows key, each pattern's key and the values of the first rows, for a pattern at its capacity, three patterns with an escaped prefix, a tie, a pattern with no share, and spaces past `2^63` and `2^128`. |
| `tests/vectors/kernel2-streams-vectors.json`, `countedLayouts` | Section 8.1's counted layouts: the path's key label and key, `e`, `sigma` for every rank, the slot values, the expected counts as exact fractions and the counts per parent row with their offsets, and the parent of the first, the last and a run boundary child row; with no shape, with bins and a minimum, with levels whose slot values total the child rows, with a parent condition, with a hook alone, with a hook and tied expected counts under a shape, with a constant hook, whose counts equal the shape's alone, and with three `one_to_one` layouts, one whose allotment the cap moves from a parent of class `1` to one of class `0`, one the cap leaves as the allotment, and one under a hook that moves two spare children by `y`. |
| `tests/vectors/kernel2-streams-vectors.json`, `exactAllocations` | Section 8.3's exact allocations: the path's key label and key, the class weights as exact fractions, the counts and first slots per class, and the slot and class of rows; four levels over 26 rows, the same with a `nullFraction` (a NULL class), four bins over 1000 rows (chosen rows only), and a column given the first one, with the parent class and child class of every row, the group sizes and the count of every pair of a parent class and a child class. |
| `tests/vectors/text-vectors.json` | Section 6.5's text cells: the path's key label and key, counters and blocks; one call of each method of the random source; a column of two locales; and, for each formatter and locale of `text/1`, a sha256 over its first 16 values, cut to 16 hex digits, with the first values of a few pairs written out. |
| `tests/vectors/kernel2-history-vectors.json` | Section 8.4's and 8.5's paths: each path's key label, key, counters and blocks; the layouts, chains, fits, ended entities and reasons of chosen entries, and the derived counts and allotments of chosen projections. |
| `tests/vectors/kernel2-transforms-vectors.json` | The logarithm's and AS241's constants by bit pattern; `log` and Φ⁻¹ at their region edges; per declaration, the binary64 constants of section 5.3 and the `z` bits and units of each probed `uniform53`, a declaration whose tails are taken as zero among them; the exponential's units. |
| `tests/vectors/kernel2-copula-vectors.json` | Section 8.6's copula path: the key label, key, counters and blocks of chosen rows, and for each `u`, `z`, `x`, the bin thresholds, the bin and grid index and the value, and the plan's `alpha`, factor and its digest, for three small copulas: one whose matrix passes, one that is shrunk, and one with a bin of weight zero. |
| `tests/vectors/kernel2-counted-given-vectors.json` | Section 8.1's counted layouts given a class of a parent column: the path's key label and key, `e`, the classes of the column with each one's weights, the class of each eligible parent, `sigma`, the slot values, the expected counts as exact fractions, the counts per parent row and their offsets, with and without a hook. |
| `tests/vectors/kernel2-binned-given-vectors.json` | A column drawn given a column drawn from bins (SEAM-FIDELITY-SPEC.md section 2): for chosen rows, the key, counters and blocks of each column's own cell path, the bin and class the parent drew, the place inside the bin and the value, the class named by the text of its lower edge. |
| `tests/vectors/kernel2-dates-vectors.json` | The dates stream of EXPR-SPEC-2 section 7: its key label, key, counters and blocks at positions 0, 1 and 257 for a DATE column and for a TIMESTAMP column, and the cell path of a hidden column; the thinning positions 2, 3 and 256 and a thinning run over a fixed intensity. |
| `tests/vectors/kernel2-association-vectors.json` | Section 8.7's pairing: for five layouts (sparse, repeats allowed, capped, moved by the Gale-Ryser step, and dense, laid out again whole), the `associate` path, its stubs and switches keys, each side's parent rows, shape and degrees, the rows, the moves, what the repair did and the second side's parent of every row. |
| `tests/vectors/kernel2-continuation-vectors.json` | Section 8.8's continuation: the `continue` path's key label, key, counters and blocks at positions 0 to 3 and `256`; chosen entities' state at `G` and first steps under `length` (inside and past the last edge), a histogram dwell, an exponential dwell with an `open` share and a family; ends by a hazard per level under `closeLast` and `finalVersion`, an end at the instant of a change, `dayBefore`, and bins closed above in a length and in a dwell; a histogram dwell past its last bin with an `open` weight; uncut lags and record times held to the first unit after `G` and to the previous record, one where the previous record binds, and a TIMESTAMP chain with a DATE date column. |
| `tests/vectors/kernel2-arrival-vectors.json` | Section 8.8's new entities: the `arrive` path's key label, key, counters and blocks at positions 0, 1, 2, `256` and `257`; for four rates (one rate, `month` and `dayOfWeek`, `dayOfWeek` and `hourOfWeek` on a TIMESTAMP chain, and an envelope 2.5 times the rate), the first candidates with their uniforms, milliseconds after `G`, start, whether each is kept, the genesis entity whose parent it takes, its first levels and its first steps; its row `N + m` with one cell's counter, uniform and level there, its place `E + m` with the INT key and the identifier of that place, and the uniform of its `c`'s lag; and the edges: a gap that rounds to 0 and is taken as 1, and starts at, just before and just after a midnight. |

Words, keys and binary64 values are written as hex digits. Integers that can exceed `2^53` (uniforms, bounds,
domains, images, thresholds) are decimal strings; small ones (ordinals inside a path, draw indices, attempts, lengths,
scales, permutation items, a table's length) are JSON numbers. The vectors pin each rule at chosen points, edges
first. A change to any rule here moves a vector, and a moved vector is a `kernelVersion` change with a
`GOLDEN-CHANGELOG.md` row, as KERNEL-SPEC says of its own rules.

## 12. A path that only an opt-in declaration reads is additive

A feature that adds a seed-tree path (a stream for a value the generator did not draw before) does not change
`kernelVersion` when every one of these holds:

1. **A new declaration reads it, and only that declaration.** The path is drawn only for a bundle that
   declares the feature, in a key of the Simulation or the contract that the engine did not read before. A bundle
   without the key draws nothing on the path.
2. **Its address is new.** The path has a label no existing path has, built by section 2's derivation, so its key
   is not the key of any path a bundle already draws on.
3. **Nothing that exists moves.** No existing path changes its address, its derivation, the number or order of its
   draws, or what a draw's word is read as. The streams of every other cell, column and table of the run, and so
   every digest of a bundle that does not declare the feature, are the bytes they were.
4. **Its words are pinned.** The vector files hold the new path's key, counters and blocks, so an implementation is
   held to them as it is held to section 11's.

Such a feature is additive: a kernel `0.2.0` plan written before it replays to the digests it had, and a plan
written after it that does not declare it has the same digests as one written before. The declaration is in the
bundle, so it is part of `inputDigest` and the run seeds from `H` as before.

A change that breaks any of the four is not additive and is a `kernelVersion` change with a `GOLDEN-CHANGELOG.md`
row: a draw that an existing declaration starts to make, a path whose address is another path's, a rule that
changes what a recorded draw means, or a default that a bundle which declares nothing would now take. The
same holds for kernel `0.1.0` and KERNEL-SPEC.md, whose seed-tree paths are in its section 3.

The dates stream (EXPR-SPEC-2 section 7, `R` the canonical JSON of `["dates", <column>]`) and the cell path of a hidden
column are additive under conditions 1 to 4. (1) Only `lifetimes`, `within`, `rates` and `hiddenColumns` read them: a bundle that
declares none of the four draws nothing on either path, and a column with no `rates` entry draws position 1 of its dates
stream alone, while one with an entry takes proposal `k` at position `1 + 2k` and its test at `2 + 2k` for `k` below 128. (2) The label's first `R` element, `"dates"`, is no element any
contract or bundle rule's `R` holds, and a hidden name is one no contract column has (a hidden name that is a contract
column's is refused), so each address is new. (3) Nothing that exists moves: no existing path changes its address,
derivation, draws or reading, and every other cell, column and table keeps the bytes it had. (4) `tests/vectors/kernel2-dates-vectors.json`
holds the key, counters and blocks of the dates stream and of a hidden column's cell path.

The text stream of section 6.5 meets all four. (1) Only a column listed under `text` reads it. (2) Its `R` starts with
`"text"`, which no other rule stream's does. (3) Nothing that exists moves, and a text column keeps its NULL draw on its
own cell path. (4) `tests/vectors/text-vectors.json` holds the key label, the key, the counters and the blocks.

The paths of section 8.4 meet all four. Each has at the place after `exposeId` a literal no other shape has there, a
bundle without a `history` entry never reads them, nothing that exists moves, and
`tests/vectors/kernel2-history-vectors.json` pins their keys, counters and blocks. No plan document enters an entry
for `H`: a plan document holds the window, and the seed tree's root folds in every `H`, so the root and every stream
are the same under a window that grows, and a history's emit is the same byte for byte under two windows with the
same `until`. The `lag` and `kind` paths of section 8.5 meet them the same way. So a history and its projections are additive: a kernel `0.2.0` plan written before them replays to the digests it had.

The copula path of section 8.6 meets all four. (1) Only a bundle that declares `fidelity.copula` reads it, in a key
of the fidelity block that the engine did not read before. (2) The literal `copula` stands at the place after
`exposeId` where no other shape has it, which the shape table of `tests/kernel2` checks for every shape. (3) Nothing that exists moves, and a
copula column's own cell path keeps its null draw at the index it always had. (4)
`tests/vectors/kernel2-copula-vectors.json` holds the key label, the key, the counters and the blocks.

An example of a declaration that adds no path at all: a column drawn given several columns (`given` a list,
SEAM-FIDELITY-SPEC section 2). It draws on its own column's path at the index every categorical column draws at,
and the combination of its parents' levels only chooses the table of weights the uniform is searched in. It
satisfies 1 to 4 trivially, so a kernel `0.2.0` plan that declares it replays on any engine that reads the list. So does a column drawn given
a column of a linked row (`given: <relationship>.<column>`): the level of the parent's final value picks the same
kind of table, the cell is drawn on its own path at the same index, and the draws of every other cell are the bytes
they were. So does a column drawn given the bin of another number column (SEAM-FIDELITY-SPEC.md section 2): the
parent's own draw chose the bin, the bin picks the table the child's uniform is searched in, the child's cell is
drawn on its own path at the index every histogram or categorical column draws at, and
`tests/vectors/kernel2-binned-given-vectors.json` pins the cells. The same holds for a `conditions` group that
fixes a categorical column drawn given a bin (CONSUMER-QUERIES-SPEC.md section 10).
