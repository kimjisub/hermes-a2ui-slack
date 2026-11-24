# Vendored code

Files in this directory come from the A2UI project (https://github.com/a2ui-project/a2ui,
commit `c26be2dd087b541c46e0296c164ae13bf35f7836`), Copyright 2024 Google LLC, licensed under the Apache License 2.0
(`LICENSE-APACHE-2.0`). Each file's header names its source path and lists the changes made.

- `a2ui_regex_subset.py`: the A2UI regex dialect parser, static safety checks and Python
  translator used by the `regex` catalog function.
- `a2ui_expression_parser.py`: the `${...}` expression parser used by `formatString`.

`../catalogs/basic_catalog_v1_0.json` is the A2UI v1.0 basic catalog
(`catalogs/basic/v1/catalog.json` in the same repository and commit), unmodified, under the same
license. The plugin validates components and function calls against it.

The rest of this repository is MIT licensed (see `../LICENSE`).
