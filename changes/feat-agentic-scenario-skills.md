### Added

- The scenario skill and the archetype skills of the model-assisted mode, in the unpublished
  `flux-engine-agentic` distribution. A call's answer is one whole number for each group of a
  multiplier it may name, one for each target of each group of a row, and nothing else; the kernel
  judges each entry it yields exactly as it judges a person's (the parameter's bounds, the caps in
  nats with the pull-back, `seq`, `from` and `author`), in canonical order, the scenario's first and then each archetype's. An entry the
  kernel takes is written to the entries log and synced before any row of its tick is made, and
  the tick's leaf binds it; an answer that comes to the value in force already writes none. Where
  the scenario and an archetype answer for one group at one tick, the scenario's answer holds
  unless the kernel refuses it. A model that does not answer, or an answer that changes nothing,
  leaves every row as it was.
- A resume, a regeneration and a replay judge the same proposals again from the stored outcomes and
  check that each gives the entry the log holds; none writes an entry a second time, and a replay
  and the regeneration of a committed tick write nothing. A prompt holds the clone's
  own counts, the bounds `open` states and names; it holds nothing of the bundle's rows and rates,
  nor of what the kernel made of an earlier answer. `flux-engine-agentic` also holds the default
  model's lock entry, OLMo 2 1B Instruct at Q4_K_M.
- `FLX-4123` (the entries log of a model-assisted clone does not hold what its stored outcomes
  yield).

### Changed

- `flux_engine.clone.calls.CadenceDriver.before_tick` takes the tick's `Kernel` as a second
  argument, and the hook gains `require_bound(bound, tick)`, which `resume --from genesis` asks
  before it cuts anything. The hook came in with the skill runner and is in no release, so no
  released interface changes. `resume --from genesis` of a model-assisted clone also cuts the model's entries that no
  committed leaf binds from the entries log, as it cuts the outcomes that yielded them; it refuses
  (`FLX-4123`) when a person's entry follows them.
- `resume_clone` and `step_clone` refuse a clone that asks a model when they are given no skills
  (`FLX-4122`), and `add_entry` takes a person's entries only on such a clone.
- An entry that would take a clone's entries log past the 64 MiB it is read under, or a line past
  64 KiB, is refused, a person's or a model's. Before, it was written and the log could not be read
  again.
- A clone that asks no model keeps every byte: its leaves, segment manifests, checkpoints and
  entries log are unchanged.
