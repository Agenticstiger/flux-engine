### Fixed

- `flux_engine.clone.start_clone` checks that its `agentic` argument has the methods of a driver before it reads the run or
  makes the clone directory, and raises `TypeError` naming the ones it lacks. A value with none of them, such as a text,
  raised `AttributeError` and left a clone directory with no tick behind.
