### Fixed

- `fluxsim clone export` writes a clone in which several events emits read one history and one of them has a `lag`. It
  refused almost every such clone, saying that the streams do not agree on the versions of the history. The export now
  holds the changes that every one of these streams has recorded. An event about a later change is left out of its
  table, and the report counts such events for each stream and names the stream that is behind: a line
  `events left out of ...` in the text, `eventsLeftOut` in the JSON document. The clone keeps them, and an export of a
  later tick has them. The export of a clone with one events emit for each history is as before.
