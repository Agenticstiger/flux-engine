### Fixed

- `fluxsim apply --run-id` now refuses a recorded plan whose `generatorDigest` for an emit is not the one this engine works out for it, with the new `FLX-2126`, before it writes anything. Before, a plan recorded by an engine whose generator had since moved without a plan-era key was written out again with other rows and no word, and only `fluxsim replay --assert-digest` showed it. A recorded plan is built under its own era, so a plan made before a plan-era key keeps its digests, and `fluxsim replay` is unchanged: it reports a moved run as `FLX-2106`.
