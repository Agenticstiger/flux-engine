### Fixed

- When the plan refuses one of the histories `init` writes, `init` leaves out that history
  alone, says why in its report and checks the bundle again. It wrote the bundle without any
  history, and without any projection, whichever one was refused. A history that is refused loses
  its projections first, and a projection that is refused goes alone. A refusal that names neither
  a history nor a projection still leaves out all of them.
- With `--window`, `init` exited 1 when the plan refused one history or projection. It now leaves
  it out when the plan refuses the same one by name without the window. A refusal that only the
  window causes is still reported, and nothing is written.
