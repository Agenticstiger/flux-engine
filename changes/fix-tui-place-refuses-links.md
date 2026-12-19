### Fixed

- The `fork` and `export` commands of the `fluxsim clone tui` palette refuse a place whose path
  crosses a link or a file, as the MCP tools refuse such a path, so a link under the root cannot
  lead a fork or an export out of it. A bare fork name goes under `.flux/clones`, so a link there
  refuses it too, and the message names that place. A place through folders alone is taken as
  before.
