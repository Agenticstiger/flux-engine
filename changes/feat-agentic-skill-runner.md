### Added

- The model-assisted mode's skill runner and outcome store, in the unpublished `flux-engine-agentic`
  distribution. Every model call's outcome (the server's bytes, a timeout, a transport error or a
  budget refusal) is stored and synced in the clone's `outcomes/` store and indexed in
  `outcomes.ndjson` before the tick that rests on it is made; each tick leaf of such a clone binds
  its calls; a replay, a resume and a regeneration read the stored outcomes and never ask a model.
  The library functions `start_clone`, `step_clone`, `resume_clone` and `replay_clone` take the
  skills as `agentic`. No command line reaches it yet and `fidelity: agentic` stays refused.
- `FLX-4119` (an outcome store or its index is not valid), `FLX-4120` (a replay or a resume holds
  no outcome that matches a call), `FLX-4121` (a skill call is refused before a request is built)
  and `FLX-4122` (a clone that asks a model is refused by a command that does not read its
  outcomes yet).

### Changed

- A clone checkpoint's header states how many outcomes its clone's outcome index held by its tick,
  and a resume refuses an index that holds fewer. Clones that ask no model keep every byte: their
  leaves, segment manifests and checkpoints are unchanged.
- `fluxsim clone verify`, `clone export` and `clone fork` refuse a model-assisted clone with
  `FLX-4122`; they do not read its outcomes yet. Every other clone is checked as before.
