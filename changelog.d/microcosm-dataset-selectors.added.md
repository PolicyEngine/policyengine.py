Add Microcosm selectors for the certified US national and local-area datasets and accept `--data-producer microcosm` in the release certification CLI. Existing selectors and certification metadata remain supported.

Managed US flat year files now record the source SHA-256. `ensure_datasets` regenerates them when the recorded hash is missing or differs from the bundle's pin.
