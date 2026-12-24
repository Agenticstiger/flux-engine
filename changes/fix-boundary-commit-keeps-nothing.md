### Fixed

- `fluxsim boundary commit` keeps nothing in its state directory when it refuses records whose
  document no reader would take: a level or a name longer than 65,536 characters, or with more than
  30 combining marks in a row. `fluxsim explain FLX-5044` names both limits.
