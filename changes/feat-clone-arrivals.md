### Added

- A clone's population can grow. A history's `continuation` entry takes `arrivals`: `perDay`, the rate of new entities, and
  optionally the seasonal factors `month`, `dayOfWeek` and `hourOfWeek`. Each new entity's first event is a `c`, and it then
  changes and ends as every other entity does. The same bundle and seed give the same entities at any tick size, for one run or
  many steps, and after any resume.
- `fluxsim plan` prints the rate of new entities, the rate they are drawn under and how long the natural key has room for.
- `fluxsim clone verify` holds each new entity to one `c`, in the window it comes in, and a `c` of any other entity still fails.

### Known issues

- A history gains entities only when its natural key has room: a STRING or uuid identifier, or an INT with no declared range
  or bins. Any other key is refused at `plan` by name, the built-in demo world's and one that follows an identifier format
  among them.
- `fluxsim clone export` refuses a clone whose history declares `arrivals`.
- The statistical line `ends` of `fluxsim clone verify` follows the entities a clone started with. The report lists the ends of
  later ones under `notYetChecked`.
- An entry cannot change the rate of arrivals yet. A range opened for it in `spec.clone.open` already sets the rate they are drawn
  under, so with `arrivals` declared that key needs `times` and takes no `by`; `fluxsim plan` refuses it otherwise, and refuses
  any other key under `arrivals`.
