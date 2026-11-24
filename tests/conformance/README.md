# Vendored A2UI conformance cases

`functions_v1_0.json` and `expressions_v1_0.json` are the `evaluate_function` and
`parse_expression_template` cases for protocol 1.0 from the A2UI conformance suite
(`conformance/core/functions.yaml` and `conformance/core/expressions.yaml` in
https://github.com/a2ui-project/a2ui at commit `c26be2dd087b541c46e0296c164ae13bf35f7836`), converted from YAML to JSON
with the `features` field dropped. They are Copyright 2024 Google LLC and licensed under the
Apache License, Version 2.0 (see `../../_vendor/LICENSE-APACHE-2.0`).

`tests/test_conformance.py` runs every case against this plugin's function implementations.
