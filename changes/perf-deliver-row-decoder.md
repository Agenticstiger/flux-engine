### Changed

- A delivery reads the rows of an emitted stream about three times faster. It decoded each line with a call
  that built a new JSON decoder for every line; it now builds one decoder for a stream and gives each line to
  it, and a line that is not exactly one clean value goes to the call it used before, so every row, refusal
  and error is the one it was. Every sink gains: on the scaled devices bundle reading a row fell from about
  2.1 to 2.8 microseconds to about 0.6 to 0.95.
