### Changed

- A bundle's store holds a conditional weight table of up to 64 MiB, just under 8.4 million cells, where it held
  32 MiB. The parameter register lists a table of more than 4,194,304 cells as blocks, one for the cells each entry
  decides, with their count and the digest of the blob that holds them (register format 1-5-0). It listed every cell,
  about 500 bytes a cell in plan and validate. A smaller table keeps its record, its digest and its plan.
- `fluxsim calibrate --fit` refuses a parameter that names a place in such a table (`FLX-3717`), and a table of that size
  with a name that is not in Unicode NFC, or that holds a NUL, is refused (`FLX-3105`).
