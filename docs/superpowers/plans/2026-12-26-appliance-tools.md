# Appliance controls and reporting implementation plan

The approved 0.33–0.36 roadmap covers native scheduling, observable
command outcomes, programme estimates, historical consumption, maintenance
and discovery across categories. Keep protocol data in `aiodollin`, account
state in the coordinator, and rendering in shared panel and Lovelace modules.
Use Python 3.12+, HA 2025.3+, Lit, pytest, and the browser fixtures.

## Constraints and review

Preserve entity IDs and cooperative mode. Only send explicit user commands.
Unknown capabilities grant no additional controls. Never infer actual
consumption from an estimate. Never include account secrets or serial numbers
in diagnostics or tests. Keep all versions local. Verify each step in isolation.

## 0.33 · Schedule and verify

- [x] In `tests/test_command_tracking.py` submit a pending command. Require a
  newer matching device report. Reject an optimistic echo, a poll that
  started earlier, and a delayed response for a superseded command.
- [x] Drive `coordinator.py` and `command_tracking.py` from accepted observations.
  Keep the latest outcome per appliance. Expire unconfirmed sends without retry.
- [x] Test E1 scheduling, cancellation, incompatible selections, midnight
  and impossible finish times. Implement native appointments in
  `aiodollin/api/devices.py` and `dishwasher_schedule.py`. Preserve the draft
  on rejection. Expose both actions in the dishwasher planner.
- [x] Run `pytest --no-cov -k 'schedule or command_tracking or dishwasher or push'`
  and browser checks. Commit the paired 0.33.0 bump.

## 0.34 · Estimate costs

- [x] Test recognised models, ranges, unsupported extras, missing measurements,
  a free tariff, and both units. For example, 10 L at 40 per m³ costs 0.40.
- [x] Implement verified programme data in `aiodollin/estimates.py`,
  tariff options in `config_flow.py`, and cost calculation in `estimates.py`.
  Render estimates next to the selected programme with units and provenance.
- [x] Run `pytest --no-cov -k 'estimate or config_flow or panel'` and browser
  checks. Commit the paired 0.34.0 bump.

## 0.35 · Consumption history

- [x] Test date alignment, missing samples, unfinished days, repeat imports,
  different accounts, and HA recorder compatibility.
- [x] Add dated measurements to `consumption.py`. Register the explicit
  admin import in `history.py`. Render daily and monthly series on a
  statistics tab with unit-aware costs and programme usage where known.
- [x] Run `pytest --no-cov -k 'history or consumption'` and the panel fixture.
  Confirm on HA that bucket shapes match real reports. Commit 0.35.0.

## 0.36 · Maintenance and cloud catalogue

- [ ] Test missing counters, first readings, resets, sparse history, unknown
  categories, unloading and removal. Do not invent baseline refill dates.
- [ ] Add per-appliance maintenance records and bounded cycle observations.
  Surface service actions and forecasts only for supported metrics.
  Show searchable catalogue data separately from bound appliances. Use
  `DeviceCatalog` and `CategorySpec` to distinguish native and generic support.
- [ ] Test using synthetic appliances of different types. Run `pytest`,
  `ruff check custom_components tests scripts`, `python scripts/check_translations.py`
  and browser checks. Commit 0.36.0. Stage only tracked integration files for HA.
  Verify backup, configuration, file checksums and status after deployment.
