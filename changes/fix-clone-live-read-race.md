### Fixed

- Reading a running clone's `live.json` or `control.json` while it is being replaced no longer refuses it as a file with
  more than one name. The reader opens the file again and checks it from the start, five times at most, and then refuses
  it as replaced. A paused clone could be reported as running when its `live.json` was refused this way, and a clone
  started with `detach=True` could show no `live.json` just after it started. A file with a second name (a hard link) is
  still refused at once.
