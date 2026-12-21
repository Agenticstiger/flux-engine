### Fixed

- A run made with `FLUX_CHECK_MEMOS` set stops on a memo whose key misses an input where rules are set on arrays,
  rows are made together, a column pass runs, parent rows are read ahead or made whole, and a parent's values
  are tabled. Those places took the mismatch for an error that sends the slice to the rows' path, so the run went
  on with the memo's value. A run made without the variable is unchanged.
