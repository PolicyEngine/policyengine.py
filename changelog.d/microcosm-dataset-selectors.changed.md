Managed US flat year files now record their source SHA-256. `load_datasets` refuses a managed flat file whose recorded hash is missing or differs from the bundle's pin. `ensure_datasets` regenerates it when given the bundle key or an exact URI identifying the pinned artifact.

US result keys and year filenames now use the full local filename stem. For `sample@local.h5`, the 2024 result is `sample@local_2024` and its file is `sample@local_year_2024.h5`. `create_datasets` raises `ValueError` for a missing explicit local file before writing any year files, except for inputs an earlier request can produce.

Unpinned US requests refuse hash-stamped flat year files. When the bundle has a pin for the same filename stem, new unpinned year files go into a subdirectory keyed by the resolved local path or URI and leave managed files available. If the stem has one bundled SHA-256 and the new file is absent, `load_datasets` and `ensure_datasets` can still reuse a current flat year file whose stamp has no source hash.

`managed_microsimulation` records verified source provenance for explicit Hugging Face URIs that exactly match a bundle pin. US runs also apply any legacy SPM declarations registered for that pin, including those for the ACS-local release. Managed scoping is unavailable for sources that require these declarations.
