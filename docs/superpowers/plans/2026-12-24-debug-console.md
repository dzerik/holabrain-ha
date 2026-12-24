# Debug Console Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an administrator debug tab with bounded transport tracing, model inspection and manual MQTT publication through the active connection.

**Architecture:** Keep transport observation and publish receipts in the HA-independent client. A focused HA debug manager owns redaction, capture sessions and response services; a separate static ES module renders the tab. Model inspection is the first usable slice and never replaces an appliance's resolved profile.

**Tech Stack:** Python 3.12+, HA 2025.3+, existing httpx/Paho 2.1+, vendored Lit ES modules, pytest, Node syntax checking and a browser fixture. No new runtime dependencies or frontend build.

**Spec:** `docs/superpowers/specs/2026-12-24-debug-console-design.md`. Written spec approved in chat; subsequent user requirements add paired device HTTP bodies and inspection of an unbound model.

## Global Constraints

- Preserve core isolation, existing entity IDs, state ordering, certificate handoff and cooperative account policy.
- Known topics and arbitrary valid topic/payload use the existing active MQTT connection; no extra login, certificate request or broker connection on publish.
- All four new services enforce administrator access on the server; current ordinary-user panel access stays intact.
- Capture default off; duration 15 minutes by default, range 1–60 minutes. Global journal: 1000 events / 4 MiB; one stored event at most 8 KiB. Observed-topic index: at most 1000 topics per entry, excluded from export.
- Topic: 1–1024 UTF-8 bytes, no NUL/`+`/`#`. Payload: at most 64 KiB. QoS 0/1/2, default 0; retain default false. One outstanding manual publish per entry, wait at most 10 seconds.
- Device command/query and model dictionary JSON bodies are allowed; all HTTP headers and bodies of login/token/certificate/other routes are excluded. Redact before storage, response or export.
- HTTP request/response pairs share a local `exchange_id`; match device events by appliance and dictionary events by model.
- UI fetch at most once per 2 seconds while visible; stop timers on hide/disconnect and reject stale account responses. EN/RU frontend; all five HA translations for services/errors.
- Tests are offline and synthetic. Never read credentials, `.env`, private key files or user's draft `docs/community-post.md`. Do not modify AGENTS.md.
- Every commit bumps both version fields. Plan checkpoint 0.22.7; task target versions below are minima, adjust against actual current version after fixes. No signature/Co-Authored-By/session link.

## Review Focus

1. A nonadministrator cannot fetch bodies/topics, export a trace, change capture or publish; rejected calls cause no network activity (Tasks 1 and 4).
2. Nested/case-varied secrets, PEM and oversized/non-JSON bodies cannot leak through journal entries, truncation or exports; stopped/unloaded callbacks cannot resurrect capture (Tasks 2–4).
3. Concurrent exchanges for different models/devices retain the right request/response pairing, and inspecting another model leaves current inventory/capabilities/entities unchanged (Tasks 1, 2 and 5).
4. A publish crossing disconnect, renewal or shutdown reports actual/unknown delivery, never selects a candidate or another account, and does not invent a fresh device state (Tasks 2 and 4).
5. Account switches, hidden tabs and late UI responses cannot show another account's trace or leave polling behind; opening a tab performs no cloud request in cooperative mode (Tasks 4 and 5).

## File responsibilities and sequence

| File | Responsibility |
| --- | --- |
| `aiodollin/trace.py` (new) | Immutable transport event, optional sink and machine-body route policy. No HA imports. |
| `aiodollin/transport/http.py`, `mqtt.py`, `client.py` | Emit events; publish validated bytes and provide bounded receipt waiting. |
| `redaction.py` (new, HA side) | Shared diagnostic field set and debug sanitization/limits; diagnostics re-exports its prior constant. |
| `debug_journal.py` (new) | Bounded sanitized journal, epochs/cursors, selected-entry clearing and topic index. |
| `debug.py` (new) | Entry bindings, thread-safe capture gates, timers, cached info, owner lifetime and export. |
| `debug_services.py` (new) | Four admin service schemas/handlers and error translation. |
| `__init__.py`, `coordinator.py` | Hook manager/bindings into setup/shutdown and active-client publish. |
| `www/holabrain-debug-panel.js` (new) | Separate Lit debug component and its timers/requests/editor. |
| `www/holabrain-panel.js`, `www/i18n.js` | Third admin tab and localized text, retaining existing device/diagnostic tabs. |

Tasks execute sequentially because they share transport and coordinator interfaces. Do not start multiple implementation writers on those files.

### Task 1: Query a model through an admin HA action

**Files:** `debug_services.py` and `redaction.py` (new); `__init__.py`, `aiodollin/api/capabilities.py`, `diagnostics.py`, `services.yaml`, `strings.json`, five translations, `icons.json`; tests `test_debug_services.py` (new), `aiodollin/test_capability.py` and existing `conftest.py`; docs/capabilities.md, changelog, version files.

**Consumes:** `entry.runtime_data.coordinator.client.capabilities`, existing `CapabilityProfile.to_cache()`, `async_register_admin_service` with response support.

**Produces:**

```python
# Backwards-compatible optional decoding metadata; the wire request still sends only model.
class CapabilityApi:
    async def async_get_profile(
        self, model: str, *, device_type: str = ""
    ) -> CapabilityProfile: ...

def async_setup_debug_services(hass: HomeAssistant) -> None: ...
def redact_debug_value(value: object) -> object: ...  # independent copied JSON value
```

`holabrain.inspect_model` requires `config_entry_id`, uppercase-normalized 8-character alphanumeric `model` and normalized `device_type` (`0xNN`). ONLY response: `{"model": NORMALIZED_SN8, "queried_at": ISO_UTC, "profile": <redacted to_cache()>}`. Type is the requested decoding context, not a physical-device verification. Use `coordinator.client.capabilities.async_get_profile`; do not call `async_resolve` or update coordinator profiles/cache. Validate a loaded HolaBrain entry explicitly; error out for a foreign/missing/unloaded entry. Cloud errors become translated HA exceptions with safe business code, not raw credentials or guessed fallback success.

- [x] Read the relevant service/HA setup and capability symbols with Serena. Preserve old `async_get_profile(model)` callers. Move `TO_REDACT` into `redaction.py`, import it back in diagnostics to preserve its old import location; extend debug sanitization without a diagnostics/coordinator import cycle.
- [x] Write the first regression and admin/nonmutation/error cases in `tests/test_debug_services.py`:

```python
async def test_unbound_model_lookup_does_not_replace_current_profile(
    hass, setup_integration, config_entry, cloud
):
    assert await setup_integration()
    coordinator = config_entry.runtime_data.coordinator
    before = {k: v.to_cache() for k, v in coordinator.capabilities.items()}
    devices = dict(coordinator.devices)
    cloud.capabilities["MODEL001"] = [
        "power_wash", {"modelValue": [{"soak": "8"}]}
    ]
    result = await hass.services.async_call(
        "holabrain", "inspect_model",
        {"config_entry_id": config_entry.entry_id,
         "model": "MODEL001", "device_type": "0xE1"},
        blocking=True, return_response=True,
    )
    assert "power_wash" in result["profile"]["features"]
    assert result["profile"]["params"]["mode_codes"]["soak"] == "8"
    assert {k: v.to_cache() for k, v in coordinator.capabilities.items()} == before
    assert coordinator.devices == devices
```

Also test a second model, cooperative explicit request, nonadmin `Context(user_id=...)`, malformed model/type, unknown model and unloaded/foreign entries. Count cloud requests on rejected calls using existing `FakeCloud.calls`; no real model/serial in fixtures.
- [x] Run `.venv/bin/python -m pytest --no-cov tests/test_debug_services.py tests/aiodollin/test_capability.py`; record expected missing-service/API RED.
- [x] Implement the optional forwarding and register the read-only service from `async_setup`. The core forwarding is `return await self._dict_resolver.async_get_profile(model, device_type=device_type)`; service response is `redact_debug_value(profile.to_cache())` wrapped with UTC time.
- [x] Add service fields/errors/icons and all five translations, model-inspection docs and changelog. Run focused tests, translations, Ruff, isolation and full pytest once before committing. Target 0.23.0, commit `feat: inspect an unbound appliance model through Home Assistant`.
- [x] User-requested manual milestone: after code checks, stage this committed component with a rollback copy, validate HA config and load it on the already-authorized HA target. Call `holabrain.inspect_model` once for `760EY171`/`0xE1` through the selected existing account. Preserve the current appliance profile and report only sanitized capability results. This is a separate manual cloud read, never an automated test or a device command. If the cloud rejects it, report its real outcome.

### Task 2: Transport events and MQTT publish receipts

**Files:** new `aiodollin/trace.py`; modify `transport/http.py`, `transport/mqtt.py`, `client.py`; tests `aiodollin/test_trace.py` and `test_mqtt_publish.py` (new), existing HTTP/MQTT tests, version/changelog.

**Produces these exact interfaces:**

```python
@dataclass(frozen=True)
class TraceEvent:
    at: datetime
    transport: str                 # http / mqtt
    kind: str                      # request / response / error / rx / tx / link
    direction: str                 # in / out / internal
    exchange_id: str | None = None
    path: str | None = None
    topic: str | None = None
    data: bytes | None = None      # immutable, capped at 64 KiB; never HTTP headers
    status_code: int | None = None
    business_code: int | str | None = None
    elapsed_ms: float | None = None
    mid: int | None = None
    qos: int | None = None
    retain: bool | None = None
    resource_id: str | None = None
    model: str | None = None
    truncated: bool = False

TraceSink = Callable[[TraceEvent], None]
def body_trace_allowed(path: str) -> bool: ...

# Add trace_sink: TraceSink | None = None to constructors/create; default preserves callers.
class MqttClient:
    def publish(
        self, topic: str, payload: bytes, *, qos: int = 0, retain: bool = False
    ) -> PublishReceipt: ...

class PublishReceipt:
    mid: int
    qos: int
    def wait(self, timeout: float) -> bool: ...  # blocking: executor use on HA
```

`PublishReceipt.wait` uses Paho's returned `MQTTMessageInfo.wait_for_publish(timeout)` and `is_published()`, not a separately raced MID set. Nonzero publish rc raises a typed client error. Reuse `NetworkError`/`ApiError` where their semantics fit; never leak raw exception text with a payload. Constructor `trace_sink` is optional and observation exceptions are isolated.

- [x] Write failing tests with the existing HTTP MockTransport and controlled Paho double. Pin the body policy to exactly five routes from the spec; unknown routes and login/token/certificate return `data=None` in every outcome.

```python
@pytest.mark.parametrize("path, allowed", [
    ("/v1/product/function/dict/get", True),
    ("/midea/open/business/v1/appliance/query/device-test", True),
    ("/v1/user/login/new", False),
    ("/v1/unknown/device-test", False),
])
def test_body_policy_is_explicit(path, allowed):
    assert body_trace_allowed(path) is allowed
```

Test paired requests completing out of order, error responses, observer exceptions, immutable/capped byte payloads, malformed JSON and unchanged normal HTTP return/errors. For MQTT cover exact topic/bytes/QoS/retain, disconnected/queue errors, invalid wildcards/NUL/length, early QoS 0 callback, QoS 1/2 receipts, timeout and one delivery to the existing state callback.
- [x] Run `.venv/bin/python -m pytest --no-cov tests/aiodollin/test_trace.py tests/aiodollin/test_mqtt_publish.py` and record RED.
- [x] Implement event construction around actual `_send` request/response with a fresh local `exchange_id` per attempt. Derive model/resource metadata only from known route/body shapes. Never attach headers; attach body bytes only after route allowlist. Preserve existing HTTP signing and error classification. Add raw-wire MQTT tracing independently of the state callback's JSON wrapping.
- [x] Implement `publish` with current-connection check, validation and Paho `publish`; wait only through the receipt, never inside Paho callbacks. Include `trace_sink` in the opt-in facade wiring. Run focused/core isolation/full suite once, lint, changelog/version; target 0.24.0, commit `feat: trace cloud exchanges and expose MQTT publish receipts`.

### Task 3: Bounded sanitized journal

**Files:** new `debug_journal.py`; extend `redaction.py`; tests `test_debug_journal.py` (new), existing diagnostics/snapshot tests, version files.

**Produces:**

```python
class DebugJournal:
    def __init__(self, *, max_events=1000, max_bytes=4194304): ...
    def append(self, entry_id: str, event: dict[str, Any]) -> None: ...
    def read(self, entry_id: str, *, after=0, generation=None, limit=200) -> dict: ...
    def clear(self, entry_id: str) -> None: ...
    def remember_topic(self, entry_id: str, topic: str) -> None: ...
    def topics(self, entry_id: str) -> tuple[str, ...]: ...
    def forget_topics(self, entry_id: str) -> None: ...

def sanitize_trace(event: TraceEvent) -> dict[str, Any]: ...
```

Append copies and applies shared redaction before storage even if its caller already sanitized the event. `sanitize_trace` additionally enforces protocol/body-route policy before append. Read returns `generation`, `events`, `next_cursor`, `dropped`, `reset`; event IDs are monotonically increasing, selected-entry cursor paging never skips another matching event. Default limit 200, maximum 1000 for export. Clearing affects that entry alone and changes its generation. Topic index is separate, up to 1000 distinct valid topics per entry, excluded from read/export.

- [x] Write RED tests for isolation, mutation after append/read, selected-entry clear, old cursor after reset, evictions and UTF-8 byte budget. Use a two-event journal to pin eviction:

```python
def test_eviction_and_clear_are_entry_scoped():
    journal = DebugJournal(max_events=2, max_bytes=4096)
    journal.append("a", {"kind": "rx", "value": 1})
    journal.append("b", {"kind": "rx", "value": 2})
    journal.append("a", {"kind": "rx", "value": 3})
    assert [e["value"] for e in journal.read("a")["events"]] == [3]
    journal.clear("a")
    assert [e["value"] for e in journal.read("b")["events"]] == [2]
```

Privacy tests use nested/case-varied token/password/certificate fields, PEM-shaped synthetic text, private identifiers and oversized JSON. Test the stored/read/exported result, not only a sanitizer return. Non-JSON/cut wire bodies expose format/size, not a partly redacted raw preview. Sanitized events remain valid JSON and at most 8192 UTF-8 bytes.
- [x] Run `.venv/bin/python -m pytest --no-cov tests/test_debug_journal.py`; record RED, then implement sanitization-before-store, bounded serialization and cursor behavior. Keep the existing diagnostics/snapshots unchanged through shared constant extraction.
- [x] Run journal, diagnostics and snapshots tests plus Ruff/full suite once. Internal helper checkpoint target 0.24.1; commit `refactor: prepare bounded sanitized debug storage`.

### Task 4: HA capture manager, actions and active-client publication

**Files:** new `debug.py`; extend `debug_services.py`, `__init__.py`, `coordinator.py`, services/strings/five translations/icons, tests `test_debug_services.py`, `test_debug_lifecycle.py` (new), `conftest.py`, version/changelog/docs.

**Consumes:** Tasks 1–3; existing `coordinator.client`, `push_connected`, generation guards, `device_report`, `client.push_topics(thing_code)` and MQTT activation/shutdown.

**Produces:**

```python
def get_debug_manager(hass: HomeAssistant) -> DebugManager: ...

class DebugBinding:
    def emit(self, event: TraceEvent) -> None: ...
    async def async_close(self) -> None: ...

class DebugManager:
    def bind_entry(self, entry_id: str) -> DebugBinding: ...
    def start(self, entry_id: str, *, duration_minutes: int = 15) -> dict: ...
    def stop(self, entry_id: str) -> None: ...
    def clear(self, entry_id: str) -> None: ...
    def info(self, entry_id: str | None, *, after=0, generation=None,
             limit=200, export=False) -> dict: ...

class HolabrainCoordinator:
    async def async_publish_mqtt(
        self, topic: str, payload: bytes, *, qos: int = 0, retain: bool = False
    ) -> dict: ...
```

`bind_entry` creates an owner token before client construction; a new binding invalidates its predecessor. Its thread-safe gate permits queueing only for a current active capture, and the HA-loop callback rechecks owner/session before appending. Add an optional debug binding to the coordinator constructor. Active MQTT trace goes through existing generation checks; candidate progress is recorded by lifecycle hooks without changing the state handoff. No new coordinator imports from debug services/diagnostics that form a cycle.

`info` returns account entries, selected entry status, devices with safe reference/HA device ID/model/name, known topics for the administrative form, capture status and a journal page. Build registry mapping with `async_entries_for_config_entry`, not new deprecated device lookups. Preserve raw topic choices separately from sanitized log records. Use a `device_ref` on traces and `model` on dictionary exchanges for frontend filtering. Export omits actual topic index/account credentials and returns sanitized journal data only.

Services:
- `debug_info`: ONLY; optional `config_entry_id`, `after`, `generation`, `limit`, `export`.
- `debug_capture`: OPTIONAL; required `config_entry_id`, `action` start/stop/clear, `duration_minutes` 1–60 on start.
- `mqtt_publish`: OPTIONAL; required entry/topic/payload, `payload_format` json/text, `qos` 0/1/2 and `retain`. Normalize JSON to UTF-8 bytes; text remains exact. Error on busy/disconnected/invalid or unconfirmed delivery.

`async_publish_mqtt` selects the currently active client once, publishes once, and waits in HA's executor up to 10 seconds. Track the bounded waiter so unload joins it; reject a second in-flight publish rather than queue it. Result: `mid`, `qos`, `retain`, `delivery` (`network_sent` or `broker_acknowledged`). A timeout/disconnect raises translated delivery-unknown error. Do not replay automatically or optimistically update state.

- [x] Add RED tests for all service permissions (explicit nonadmin contexts), cross-entry targeting, pure cached reads, session expiry, clear/reset, shutdown/late callbacks, timer cleanup and an entry setup failure. Observe real FakeCloud/FakeMqttBroker paths, not a stub DollinClient.
- [x] Add body-pair redaction tests through real model/state/command exchanges. Assert login/token/certificate raw canaries never reach stored/exported JSON. Assert reading `debug_info` and opening capture cause zero cloud calls even in cooperative; explicit inspect/publish remain user actions.
- [x] Add publish regressions for replacement between selection/ACK, active versus candidate transport, second concurrent call, unknown delivery, unload and unchanged freshness/state/snapshot triggers. Extend FakeMqttBroker with controlled receipt completion; preserve its existing frame semantics.
- [x] Run `.venv/bin/python -m pytest --no-cov tests/test_debug_services.py tests/test_debug_lifecycle.py tests/test_debug_journal.py`; record RED.
- [x] Implement setup/lifetime hooks, timer/gate ownership, synchronous info reads and the three admin actions. Register from `async_setup`; all backend errors use translated safe codes. Use `asyncio.shield`/bounded join for executor completion on cancellation; do not leave a worker holding an old coordinator after unload.
- [x] Run focused debug, freshness, modes, snapshot, MQTT handoff and core-isolation tests; translations/Ruff/full pytest once. Target 0.25.0; commit `feat: expose administrator debug capture and MQTT actions`.

### Task 5: Debug tab, model inspector and paired exchange view

**Files:** new `www/holabrain-debug-panel.js`; modify `holabrain-panel.js`, `i18n.js`; browser fixture `tests/frontend/debug-console.html` (new), `tests/test_panel.py`; docs/diagnostics.md, docs/capabilities.md, README, changelog, version files. No package/build tooling.

**Consumes:** four services and info schema above. Component `<holabrain-debug-panel .hass=${this.hass}>` renders only on the admin debug tab. Reuse current CSS variables/Lit styles and frontend registry helpers; do not put debug logic into the existing device cards.

- [x] Create the synthetic browser fixture before UI implementation: real Lit/component import, fake HA user/registry/services and a `callWS` request recorder. Responses must use HA's real `result.response` shape. Include ordinary-user, disconnected, live capture, JSON/text send, timeout, switching accounts with delayed old response and inspect-model states. Add a callable async `window.runDebugChecks()` that throws on failed real DOM interactions and returns completed checks; fixtures contain no live host or identifiers.
- [x] Start fixture with `.venv/bin/python -m http.server 8765 --bind 127.0.0.1`; use the available browser tool to load `/tests/frontend/debug-console.html` and run the checks. Record initial missing-module/tab RED. Backend fixtures remain in pytest; browser fixtures never connect to HA/cloud.
- [x] Implement the child with bounded reactive state and one visible-tab polling timer. Use a response-aware call helper rather than the old base `callService` (which discards responses):

```javascript
const result = await this.hass.callWS({
  type: "call_service", domain: "holabrain", service,
  service_data: data, return_response: true,
});
return result.response;
```

The child must guard request generation when account/visibility changes, release timers on `disconnectedCallback`, and avoid updates from old promises. Pause scrolling separately from capture. The topic chooser offers known topics plus custom text; format switch validates JSON before send; retain defaults false, QoS 0. Disable send on invalid/disconnected/busy and show safe backend errors.
- [x] Render paired HTTP request/response bodies by `exchange_id`, including out-of-order arrival and explicit omitted/truncated labels. Inspector sends only on click; show queried model/type/profile and allow opening its exchange without confusing it with the selected physical appliance. A/B buttons use the existing snapshot action with HA device ID.
- [x] Add EN/RU strings, responsive filters/editor/details and JSON download via a Blob from the sanitized export response. Keep at most 1000 displayed events. Other users retain the two original tabs and cannot access debug through navigation or direct backend calls.
- [x] Run `node --input-type=module --check < custom_components/holabrain/www/holabrain-debug-panel.js` and browser interaction checks on desktop/mobile widths. Extend Python panel tests to assert registered assets/version/admin-tab behavior where relevant; do not replace behavioral browser checks with text searches.
- [x] Update user docs: starting/stopping capture, body allowlist, model dictionary over HTTPS, known/custom topics, broker ACL and delivery semantics, limits and reload behavior. Run all pytest, Ruff, translations, isolation and hassfest (same current container digest used by CI, or CI itself). Target 0.26.0; commit `feat: add the debug tab and MQTT console`.

## Final acceptance and delivery

- Self-review the spec coverage and one final independent whole-branch review. If Native execution is selected, do not add redundant per-task reviewers/full-suite reruns after unchanged green code.
- Verify tests and both version fields on the final tree, no AGENTS/user draft changes, no secrets/real IDs in fixtures or comments.
- Model lookup through HA may be manually validated as requested. Ordinary debug tests use fake brokers; sending a real device command requires its own explicit reviewed message, topic and parameters.
- Report real hardware evidence precisely: model dictionary response is catalogue evidence, broker ACK is transport evidence, neither proves a function executed on the appliance.
- Keep the prepared response draft separate from repository changes: `/tmp/holabrain-reply-weissgauff-760EY171.txt`.
