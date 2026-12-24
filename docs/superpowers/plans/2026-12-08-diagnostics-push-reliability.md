# Diagnostics and MQTT Reliability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add paired cached diagnostic snapshots, per-appliance data freshness, and safe MQTT certificate renewal.

**Architecture:** Keep Home Assistant lifecycle in the coordinator and small focused helpers for snapshot storage, freshness, and certificate scheduling. Extend the existing async transport rather than introducing a second cloud client. Diagnostics expose provenance without overriding explicit vendor offline.

**Tech Stack:** Python 3.12+, Home Assistant, httpx, paho-mqtt, cryptography, pytest and existing transport-level fakes.

**Spec:** `docs/superpowers/specs/2026-12-08-diagnostics-push-reliability-design.md` (read with this plan).

## Global Constraints

- Изоляция `aiodollin` от Home Assistant сохраняется.
- Существующие entity IDs и правила управления сохраняются.
- В cooperative-режиме не выполнять автоматические account requests и relogin.
- Возраст состояния на первом этапе диагностический: универсальный TTL доступности не вводится.
- Перезагрузка записи очищает снимки; хранить два последних снимка на прибор в памяти координатора.
- Учётные данные и реальные идентификаторы в проектную документацию и тестовые примеры не включаются.
- Python >=3.12, line length 100, no new runtime dependencies, no frontend build tooling.
- All tests offline. Use the existing HTTP transport fake and MQTT spy. Never touch the live HA instance from tests or implementation workers.
- Every commit bumps both version fields. Task 1 -> 0.20.0, Task 2 -> 0.21.0, Task 3 -> 0.22.0. No signature, Co-Authored-By or session links. A review-fix commit also needs its own appropriate version bump; use the actual current version when continuing.
- Do not modify AGENTS.md or the user's untracked docs/community-post.md. No push, merge, or live deployment.

## Review Focus

1. A captured slot is immutable even when live state or an exported dict later changes; redact nested credentials and identifiers before storage.
2. An MQTT heartbeat from another appliance must not make this appliance's status fresh; an unchanged but genuine status frame does refresh its timestamp.
3. An old callback after unload or client replacement must not affect data, freshness, link state, or snapshot triggers.
4. Certificate connect/SUBACK failure or concurrent shutdown must not discard the active transport or leave timers/tasks running.
5. Cooperative mode must not silently relogin while renewing; a switch from exclusive to cooperative during renewal must stop further account requests.

## Files and responsibilities

- `snapshots.py`: bounded defensive-copy store and status-only diff.
- `freshness.py`: per-appliance receipt/provenance bookkeeping and diagnostic serialization.
- `aiodollin/transport/mqtt.py`: actual connection state and optional metadata-bearing frames, preserving existing two-argument message callbacks.
- `aiodollin/` certificate helper: pure expiry/scheduling policy, no HA imports.
- HA certificate lifecycle helper: timer, single-flight prepare/connect/swap/rollback and cleanup; coordinator remains owner.
- `coordinator.py`: integration points, generation guards, mode and unload policy.
- `diagnostics.py`, `services.py`, `services.yaml`, `strings.json`, five translations, `docs/diagnostics.md`, `CHANGELOG.md`: expose/document the behavior.

### Task 1: Paired cached diagnostic snapshots

**Files:** Create `custom_components/holabrain/snapshots.py`, `tests/test_snapshots.py`; modify `coordinator.py`, `diagnostics.py`, `services.py`, `services.yaml`, `strings.json`, `translations/{en,ru,be,kk,uz}.json`, `docs/diagnostics.md`, `CHANGELOG.md`, version files. Existing service/diagnostic tests may be extended.

**Interfaces:**
- Consumes: coordinator's current devices/data/profiles/drafts and existing device-report redaction; shared test fixtures `setup_integration`, `cloud`, `config_entry`, `entity_id_of`.
- Produces: `coordinator.snapshots`, a `SnapshotStore` with `capture(thing_code: str, slot: str, snapshot: dict) -> dict`, `export(thing_code: str) -> dict`, `forget(thing_code: str) -> None`, `clear() -> None`.
- Export returns `a`, `b` and `changes`; snapshots include `captured_at`, `label`, `status`, capabilities and diagnostic device fields. Changes compare status only and distinguish absence from null. Task 2 extends the common device report with provenance, automatically captured on subsequent snapshots.
- Service `holabrain.capture_snapshot` accepts required `device_id`, required `slot` in `a,b`, optional `label` default empty/max 80. `SupportsResponse.OPTIONAL`; compact response contains slot/time/label, not identifying account data. Never calls cloud.

- [x] Step 1: Read existing service target validation, diagnostic redaction, coordinator initialization/unload and removal paths; use Serena symbols. Read `test-driven-development/writing-good-tests.md`.
- [x] Step 2: Write store and HA service tests first. The core mutation regression is:

```python
store = SnapshotStore()
original = {"captured_at": "2026-01-01T00:00:00+00:00", "label": "idle", "status": {"power": "0"}}
store.capture("device-1", "a", original)
original["status"]["power"] = "1"
assert store.export("device-1")["a"]["status"]["power"] == "0"
```

Also test replacing only one slot; status diff with added/deleted/null keys; validation; unknown device/account isolation; no HTTP calls for capture; nested credential/id redaction in stored/exported data; snapshot cleanup on removal/unload. Use synthetic values only.
- [x] Step 3: Run `.venv/bin/python -m pytest --no-cov tests/test_snapshots.py` and record expected RED (feature missing).
- [x] Step 4: Implement store + service + diagnostic wiring. Reuse shared report construction without creating a circular import or recursively capturing previous snapshots. Validate before mutation. Keep the existing entity diagnostics contract compatible; add snapshots as a new field.
- [x] Step 5: Add all service/field/error translations, update diagnostic instructions (capture idle into a, change in app, capture b, download diagnostics; cache only, lost on reload), changelog and synchronized 0.20.0 version.
- [x] Step 6: Run focused snapshot/services/diagnostic tests, translation checker and Ruff; then bare `.venv/bin/python -m pytest` once before commit. Expected: all pass. Record RED and GREEN output in report.
- [x] Step 7: Self-review and commit only task-owned files using `feat: add paired cached diagnostic snapshots`.

### Task 2: Real link health and per-appliance freshness

**Files:** Create `custom_components/holabrain/freshness.py`, `tests/test_freshness.py`; modify `aiodollin/transport/mqtt.py`, `coordinator.py`, `diagnostics.py`, MQTT/core and push-first/resilience tests, shared MQTT fake if needed, docs/changelog and version files.

**Interfaces:**
- Consumes: Task 1 common device report and snapshot capture path.
- Produces: `MqttClient.connected: bool`, optional `on_frame` callback carrying a frozen metadata envelope (`topic`, `payload`, `retain`, receive time); preserve the existing `on_message(topic, payload)` path and avoid double-delivery when metadata callback is selected.
- Produces: `coordinator.freshness` bookkeeping with per-device diagnostic export, transport receipt separate from status receipt, last successful poll, current state source, and explicit online source/value/time. Clock injection or frozen time makes tests deterministic.
- Produces: per-connection generation token and closed guard covering frame/connect/disconnect callbacks; Task 3 must use the same guard for connection replacement.
- Keep existing diagnostic `online` if needed for compatibility, but clearly add `inventory_online` and `state_online`. Do not infer physical online from a missing field or invent vendor timestamps.

- [x] Step 1: Read existing MQTT fake/spy, state parsing and coordinator push/poll paths. Read Task 1 report for exact common-report interface.
- [x] Step 2: Write failing tests: transport exists but not connected; connect/disconnect updates actual health; heartbeat for device B leaves A status age unchanged; repeated equal real status refreshes A; successful poll records provenance; HTTP absent online is marked as default; explicit offline remains respected; malformed/unknown messages only prove transport; metadata survives delivery; exported topics contain no identifiers; capture includes provenance. Cover old generation callbacks and unload, and cooperative polling remains unchanged.

```python
# Use frozen UTC clock and the real coordinator/fake MQTT path.
# A heartbeat must change link receipt, not another appliance's status receipt.
assert after["last_status_at"] == before["last_status_at"]
assert after["state_online"] is False  # an explicit offline must not be hidden
```

- [x] Step 3: Run `.venv/bin/python -m pytest --no-cov tests/test_freshness.py` and record expected RED.
- [x] Step 4: Implement focused freshness bookkeeping, connection state and envelope. Schedule Paho events onto HA's loop; reject stale generations inside the scheduled callback, not only before scheduling. Preserve all existing push/poll/snapshot-trigger behavior. Define successful genuine status receipts using payload/channel semantics; hbt/will/metadata-only frames must not refresh all state fields. Never expose private keys, tokens, raw identifiers or misleading timestamps.
- [x] Step 5: Extend diagnostics/snapshot metadata, document field meaning and absence of universal TTL; update changelog and synchronized 0.21.0 version.
- [x] Step 6: Run focused freshness, transport MQTT, push-first, resilience, modes, diagnostics and snapshots tests, Ruff and isolation check. Run bare `.venv/bin/python -m pytest` once before commit. Expected all pass.
- [x] Step 7: Self-review and commit using `feat: report per-appliance data freshness and MQTT health`.

### Task 3: Certificate expiry renewal and safe connection replacement

**Files:** Create a pure certificate scheduling helper under `aiodollin/` and an HA lifecycle helper (e.g. `push.py`); create `tests/aiodollin/test_certificate_schedule.py` and `tests/test_push_certificate.py`; modify `aiodollin/transport/mqtt.py`, `coordinator.py`, `diagnostics.py`, applicable fake tests, docs/changelog and version files.

**Interfaces:**
- Consumes: Task 2 `MqttClient.connected`, metadata callbacks and generation/closed guards; existing certificate API, SSL builder, current account mode and shutdown lifecycle.
- Produces: one owned renewal lifecycle with expiry, scheduled next attempt, deferred/failure diagnostics and single-flight renewal; no new public action is required.
- Pure schedule policy parses X.509 validity and calculates a bounded pre-expiry delay, with retry floors and capped delay. Use `cryptography` already installed; query current official API through Context7 before code. Handle short-lived, expired and invalid certificates without a hot retry loop or setup failure.
- New connection must use a distinct client_id while old remains active. Require successful CONNACK and SUBACK for required subscriptions before swapping. Preserve old client and generation on failure. Only after a successful swap close old resources; cleanup temporary certificate files/tasks on all paths. Preserve existing file permission policy.
- Cooperative mode makes no automatic certificate/account request or silent login. Recheck mode and closed state before each account request/swap. Defer until explicit user reload or allowed exclusive renewal.

- [x] Step 1: Read Task 2 report for exact callbacks/guards. Obtain Context7 docs for installed cryptography X.509 UTC validity and Paho connection/subscription acknowledgments; verify installed versions locally without reading credentials.
- [x] Step 2: Write failing scheduling tests for validity margin, short lifetime, expired/invalid PEM, clock shifts and retry bounds. Write lifecycle tests with real fake transports for successful swap ordering, distinct client IDs, failed create/connect/SUBACK, timeout, overlapping renew requests, exclusive->cooperative transition during await, cooperative deferral, shutdown cancellation and late callbacks from old connection.

```python
# Scenario assertions on externally observable fake connections, not on a mocked algorithm.
assert old_connection.connected
assert new_connection is not old_connection
# Before new readiness failure: old remains active, no stale callback can replace state.
```

- [x] Step 3: Run `.venv/bin/python -m pytest --no-cov tests/aiodollin/test_certificate_schedule.py tests/test_push_certificate.py` and record expected RED.
- [x] Step 4: Implement policy/lifecycle; account requests use existing client and policy. Do not copy iLetComfort OEM credentials or endpoints. Make cancellation exception-safe, discard callbacks from closed/superseded generations, and avoid double subscription/delivery. Unexpected renewal failure should degrade diagnostics and schedule retry rather than fail integration setup.
- [x] Step 5: Add certificate expiry/next attempt/result/deferred reason to diagnostics without PEM/keys/token, update docs with cooperative deferral and manual reload behavior, changelog and synchronized 0.22.0 version. Keep documented uncertainty: vendor create may invalidate old credentials, mocked rollback does not prove a cloud guarantee.
- [x] Step 6: Run focused schedule/lifecycle/MQTT/freshness/snapshot/mode tests, translation checker, Ruff, isolation check; run bare `.venv/bin/python -m pytest` once before commit. Expected all pass.
- [x] Step 7: Self-review and commit using `feat: renew MQTT certificates with guarded connection replacement`.

## Final acceptance

- Fresh task review (spec + quality) after each task, then a whole-branch review.
- Every named test exists and has RED/GREEN evidence in task reports.
- Final commands: `.venv/bin/python -m pytest`, `.venv/bin/ruff check custom_components tests scripts`, `.venv/bin/python scripts/check_translations.py`, and core-isolation test if not already covered by the same final suite.
- No live deployment is part of these tasks; report tests and the remaining real-cloud certificate-swap validation honestly. A runtime install can be done as a separate user-authorized follow-up after the code is reviewable.

The three implementation tasks were committed on this branch in versions 0.20.0 through
0.22.2. The 0.22.3 follow-up covers overlapping broker deliveries, late HTTP/MQTT and
command updates, inventory subscription changes, JSON value types, online flag parsing,
and cooperative heartbeat behavior. Version 0.22.4 adds receipt-time protection for
retained subscription replays and stops automatic account work on a switch to cooperative.
Verification used synthetic devices and local broker doubles. Certificate revocation on
issuance and appliance Wi-Fi recovery still require a separate live rollout.
