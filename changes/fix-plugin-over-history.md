### Fixed

- `fluxsim plan` and `fluxsim validate` refuse a generator plugin on a table that declares a `history` (`FLX-3105`, naming the
  columns). The plugin's values replaced the validity dates, so versions could overlap, and the columns a history keeps the
  same on every version of an entity. `fluxsim verify` could pass such a run: it compares the dates only for a table with a
  `fidelity` block, and it does not compare the columns kept the same. Leave the plugin off a table that has a history. A
  plan recorded earlier still applies and replays as it was made; `fluxsim run` plans the bundle again and is refused. This
  closes the known issue of 0.20.0.
