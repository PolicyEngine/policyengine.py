Managed US flat year files now record their source SHA-256. `load_datasets` refuses a managed flat file whose recorded hash is missing or differs from the bundle's pin. `ensure_datasets` regenerates it when given the bundle key or an exact URI identifying the pinned artifact.

US result keys and year filenames now use the full local filename stem. For `sample@local.h5`, the 2024 result is `sample@local_2024` and its file is `sample@local_year_2024.h5`. `create_datasets` raises `ValueError` for a missing explicit local file before writing any year files, except for inputs an earlier request can produce.

When the bundle pins the same filename stem, unpinned US requests read and write year files only in a subdirectory keyed by the resolved local path or URI. Use `ensure_datasets(..., allow_unmanaged=True)` to build a missing source-specific year file.

`managed_microsimulation` records verified source provenance for explicit Hugging Face URIs that exactly match a bundle pin. Pinned model inputs and any pinned metadata use a pin-specific cache. US managed state and district runs derive registered legacy SPM declarations from the full ACS-local source and align them to the scoped simulation and its branches.
