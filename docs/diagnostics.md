# Collecting diagnostics

What to gather when something misbehaves, and what to attach when you want your appliance
added to the [compatibility list](hcl.md). In both cases the integration's own diagnostics
dump is the single most useful file, and it is designed to be safe to post in a public issue.

## 1. Download the diagnostics

**Settings → Devices & services → HolaBrain → ⋮ → Download diagnostics**

That produces one JSON file covering the account and every appliance on it. For a problem
with a single appliance, the device page has its own ⋮ → **Download diagnostics** with the
same content narrowed to that appliance.

### What is in it

| Section | Content |
|---|---|
| `entry` | The config entry — region, country, the option flags. Credentials are removed. |
| `coordinator` | Last update result, poll interval, MQTT connection and receipt metadata, device count, and account mode. |
| `devices` | One block per appliance. |

Each appliance block carries:

- `device_type` and `category` — the category token (`0xE1`, …) and the category the
  integration resolved from it, plus `supported: false` when the category is not modelled yet;
- `model` — the 8-character model code (`sn8`) and `firmware_version`;
- `plugin_type` and `thing_protocol` — how the appliance is reached;
- `inventory_online` (also reported as `online`) — reachability from the account inventory.
  `state_online` comes from the live status used by entities and is null when no status
  has been cached;
- `raw` — the account's own record for the appliance, redacted. This is the only place a
  field the integration does not model yet can show up, which is what makes it valuable for
  adding support;
- `capabilities` — the resolved capability profile: the features that gate which entities
  exist, and their parameters ([capabilities.md](capabilities.md));
- `status` — every status key the appliance currently reports, with its raw value. The
  authoritative answer to "why does this sensor show that";
- `staged` — values composed but not yet submitted (oven programme, dishwasher cycle);
- `freshness` — local receipt times and sources for the cached status and online flag;
- `snapshots` — the optional captures in slots `a` and `b`, and the changes between their
  status fields.

### Read connection and status freshness

`coordinator.push_connected` reflects whether the MQTT broker accepted the current
connection and it is still open. `coordinator.mqtt.subscriptions` reports requested,
acknowledged, pending and rejected subscriptions separately: an accepted connection
does not prove permission to receive appliance messages. `messages_received` counts
incoming PUBLISH messages; connection and keepalive events do not increment it.
`last_push` records the UTC receipt time of any MQTT
frame, including a heartbeat or an unrecognised message. `last_push_frame` adds the retain
flag and the channel (`dev`, `hbt`, `will`, or null for an unrecognised topic).
Appliance identifiers and full topics are omitted from frame metadata.

| Appliance freshness field | Meaning |
|---|---|
| `last_status_at` | Most recent receipt of status for this appliance from HTTP, SSE or MQTT. Receiving the same status again advances this time. |
| `last_sse_at` | Last SSE status for this appliance. Heartbeats and availability messages leave it unchanged. |
| `last_poll_at` | Last successful HTTP status read for this appliance. |
| `last_status_push_at`, `last_status_frame` | Receipt time and metadata for this appliance's most recent MQTT status frame. An online-only frame has its own provenance. |
| `state_source` | The last source to update cached status fields. Values are `http`, `mqtt`, `sse`, or `optimistic` for the local update after a command. An optimistic update leaves the last observed receipt times intact. |
| `online_source`, `online_at` | Source and local time of the current status online flag. `http_default` means the HTTP response supplied no usable online value and the integration used its existing default. |
| `last_explicit_online` | Last online value supplied by the vendor, with its source and UTC receipt time. An HTTP default leaves this observation intact. |

Receipt times come from Home Assistant's clock. The report can show a received MQTT status
frame before the first full status is cached for that appliance. A heartbeat confirms
the connection only. Exclusive-mode polling is suppressed only while every current
appliance has delivered non-retained status within 20 minutes on the active MQTT connection.
Heartbeats, online-only events, metadata and retained snapshots cannot renew that window.
Traffic from removed or unknown appliances cannot suppress recovery polling.
Freshness fields are diagnostic. Entity availability still follows the cached online flag
and the existing poll failure grace, with no universal status age limit.

Status in `query`, `change` or `deviceStatus` is accepted as an object or nested JSON string;
invalid envelopes are ignored. The `/hbt` channel marks an appliance online and `/will`
marks it offline, independently of their bodies. These events update online provenance,
not `last_status_push_at`. Commands still use HTTP and their optimistic local updates do
not count as observed MQTT status.

The additional `<region>/midea/dev/<appliance>` subscription is diagnostic: related Dollin
integrations use this channel, but its payload dialect is not established for every model.
Incoming traffic is captured while recording; it does not change appliance values or
suppress HTTP polling. Its SUBACK is optional during certificate renewal. The panel lists
it as `midea/dev` with source `diagnostic`.
The diagnostic `<region>/<region>_<appliance>/#` subscription also observes unknown
subchannels of that appliance, matching the earlier capture experiment. Both diagnostic
subscriptions are optional during renewal. Overlapping filters may deliver duplicate
frames; receipt counts are not counts of unique device events.

### Check the MQTT certificate

In the account report, `coordinator.push_certificate.expires_at` is the active client
certificate's UTC expiry time. `last_attempt_at` records when setup or renewal last
started. `last_result` can be `started`, `renewed`, `failed`, or `cancelled`. On successful
renewal the broker has accepted the new connection and acknowledged its subscriptions
for the current inventory. Status and online changes received by the replacement during
the handshake become eligible for publication at the switch, including while both clients
are connected. The broker may replay an older retained message when the replacement
subscribes. If the incumbent is connected and the appliance has cached state, that
replay can supply missing fields only. The cached online flag stays authoritative, and
the diagnostic receipt still records the retained message. A live MQTT update or
confirmed command takes precedence for the fields it updates. A later full HTTP snapshot
supersedes the earlier frame. Receipt order breaks ties in local UTC timestamps. The HTTP
snapshot can supply the current state while diagnostics still show when MQTT delivered
the last status or explicit online flag. The
integration retries the handoff if more than 128 provisional frames accumulate or if a
delayed frame predates the available observation history. Check `push_connected` for
current link health.

In exclusive mode, `next_attempt_at` gives the planned renewal or retry time. Cooperative
mode reports `deferred_reason: cooperative` and leaves the next attempt empty. To obtain
a fresh certificate manually, reload the HolaBrain entry under **Settings → Devices &
services**. Reloading uses the account session and clears diagnostic snapshots.

### Compare two states of one appliance

1. In **Developer tools → Actions**, run **Capture diagnostic snapshot**
   (`holabrain.capture_snapshot`). Select your appliance, use slot `a`, and optionally add
   a label such as `idle` (up to 80 characters).
2. Change a setting in the vendor app or start the action you want to observe. Wait for
   the updated state to reach Home Assistant.
3. Run **Capture diagnostic snapshot** again for the same appliance, this time in slot
   `b`. Download diagnostics from the appliance's device page.

The action reads Home Assistant's cache without asking the cloud for a refresh. It
replaces the selected slot. Reloading the integration clears both captures, so download
the diagnostics first. Both captures carry a UTC timestamp and the redacted appliance
report, including freshness, as it was at capture time. In `snapshots.changes`, each
changed status key has its value under `a` or `b` wherever it was present. A key with
value `null` still appears under its slot. Changes between booleans and numbers are
reported even inside lists or objects. Comparison requires cached status in both captures.

### What is already removed

The dump is redacted before it is written:

- **Credentials** — account password, access and refresh tokens, session data, the push
  channel's certificate and private key.
- **Identity** — email, phone, user id, account name, postal address, coordinates.
- **Network** — MAC address, BSSID, Wi-Fi network name and password, IP address.
- **Hardware identifiers** — the appliance's full serial number, gateway and device ids.

Redaction matches by field name at any depth, so a field the integration does not model yet
is still removed as long as it is named recognisably — but see *before you post* below.

**Appliance ids are pseudonymised, not dropped.** Each appliance appears under a stable
`appliance-xxxxxxxx` name derived from its id by a one-way hash. It cannot be turned back
into a serial number, and it is the same in every report you file, so a follow-up report can
be matched to the first one.

**The model code and the category token are kept on purpose.** `760EY179` and `0xE1`
describe a product, not a household — they identify which appliance you own in the same sense
a product page does, and without them a report cannot be acted on at all.

*(Redaction lives in
[`custom_components/holabrain/diagnostics.py`](../custom_components/holabrain/diagnostics.py);
if you find something identifying that survives it, that is worth reporting on its own — see
[SECURITY.md](../SECURITY.md).)*

### Before you post

Check these fields before sharing:

- **The appliance's name**, as you set it in the vendor app — "Kitchen dishwasher" is fine,
  a name containing a surname or an address is not. Rename it or edit the field out.
- **Anything unusual in `raw`** if your account exposes fields this integration has never
  seen. Skim that section once; it is short.
- **Snapshot labels** are copied from the text you enter. Use labels such as `idle` or
  `running` and review them before posting the report.

### Monitor the account event stream

In exclusive mode, open **Diagnostics** and expand **SSE**. Connected means the server
acknowledged the stream. The counters distinguish received business messages from
applied appliance updates. Open the journal, start capture and select **SSE** to inspect
decoded status and availability. The journal excludes the access URL, account headers
and event envelope. The heartbeat clock tracks the stream independently of appliances.
A missing stream leaves the HTTP and MQTT clients running.

The last disconnect reason survives a successful reconnect. `eof` means the stream
ended, `heartbeat_timeout` means the next heartbeat was overdue,
and `session` means the current session changed or was refused. Diagnostics do not
include the signed stream URL.

### Read cycle settings and firmware information

Select a bound appliance in **Diagnostics → Model profile**. With only one
appliance it is selected automatically. Editing the model code switches back
to a catalogue lookup. Return to the paired appliance to inspect its data.
Opening the panel does not trigger either cloud request.

- **Read cycle settings** requests the E1 programme tables for this appliance.
  Expand the automatic door opening variants to compare expected time,
  temperature, stages and excluded extras. The most recent reported temperature
  comes from the HA snapshot and can refer to an earlier cycle. The table
  does not add controls or change the capability cache. A successful read
  refreshes the estimates shown on the programme tiles for this appliance.
  Exclusive mode also requests this table once after connecting. In cooperative
  mode use this button to populate the card after each reload.
- **Check firmware** requests OTA status and, when model and version are
  known, release information. Unknown availability means the cloud did not
  supply a definite answer. HA never downloads an update or starts installation.
  A reported version alone does not identify a particular control board.

Administrators can also call `holabrain.debug_request` with `config_entry_id`,
`device_id` and action `wash_config` or `ota`. Omit `parameters` for both.

### Build and send an appliance request

Open **Diagnostics → HTTP requests** as an administrator. Choose an appliance in
the selected account. Loading the controls reads the local capability profile.
It does not send anything to the cloud. Select **Read status** to query just that
appliance. The panel displays its normalized, redacted state.

For a write, choose **Change settings** and select one or more compatible fields.
The form shows their wire keys and allowed codes or numeric ranges. Power and cycle
switches are separate commands. **Start a wash** uses the dishwasher programme
composer and requires standby. A wash zone is included only on supported models.
When changing programmes the composer clears incompatible extras. For example,
BDW 4150 does not support Power Wash on Rapid. Both the form and HA check
the selection before submitting it.
The builder covers registered scalar controls, selected native controls and the
dishwasher start sequence. Read-only fields and unmodelled appliances cannot be
used to construct arbitrary commands.

Check the generated JSON and the target before confirming. **Sending operates the
real appliance.** The server rechecks the account, device, model limits and write
guards. Changing a value clears confirmation. A successful response means cloud
acceptance. Check the subsequent state before trying again.

To inspect delivery, start capture before sending, then open the journal. The
appliance filter follows your selection. Commands go over HTTP. SSE only receives
events, and its separate acknowledgement endpoint is managed by the client.
Events can be absent, delayed or unrelated to a request.

For an offline schema lookup in **Developer tools → Actions**, use

```yaml
action: holabrain.debug_request
data:
  config_entry_id: YOUR_ENTRY_ID
  device_id: YOUR_HA_DEVICE_ID
  action: schema
```

The same action accepts `query`, `set` and `start`. The latter two require
`confirm: true` and a `parameters` mapping of approved keys to string values.
For `start`, supply all keys in `start` and omit the automatic `start_fixed` fields.

### Capture transport events through actions

Administrators can open the event journal under **Diagnostics** in the HolaBrain panel.
Select the account, optionally filter an appliance, then start capture. Search and
transport/direction/level filters affect the view; pausing scrolling keeps recording.
Expand an HTTP exchange to see its paired request and response, including explicit
labels for excluded or size-limited bodies. Copy controls provide the displayed
sanitized JSON or individual values; they also work when HA is opened over LAN HTTP.
The same tab offers snapshots A/B, a model inspector, known/custom MQTT topics and
JSON download. All users can search the entity list under **Diagnostics**.

Administrators can use **Developer tools → Actions** without changing Python log levels:

```yaml
action: holabrain.debug_capture
data:
  config_entry_id: YOUR_ENTRY_ID
  action: start
  duration_minutes: 15
```

Call `holabrain.debug_info` with the same `config_entry_id` to read cached connection
state, appliance freshness, known MQTT topics and a journal page. The `status.sse`
section includes the last heartbeat and device event, counts of rejected and duplicate
events, and successful cursor confirmations. Pass `after` and
`generation` from the previous page for incremental reads. The `export: true` flag returns only
the sanitized journal. Reading these actions performs no cloud requests. Use
`debug_capture` with `action: stop` or `action: clear` to stop recording or clear that
account's journal. Clearing keeps an active capture running. Reloading stops its capture.
Starting an active capture again keeps its existing expiry and buffered messages.
The journal includes MQTT connection, subscribe/SUBACK and ping events while capture is
active; these describe the broker connection and do not count as appliance updates.

Capture is off by default, lasts 1–60 minutes, and shares a limit of 1000 events / 4 MiB
across accounts. Each event is at most 8 KiB. Device command/query and model dictionary
JSON bodies are paired by `exchange_id`; authentication and certificate bodies and all
headers are excluded. Secrets in nested JSON strings are also removed. Non-JSON or cut
wire bodies show format/size without a raw preview. The response includes eviction counts.

Day, month and year consumption-statistics requests and responses are also visible,
including `totalEnergy`, `totalWater` and any returned detail arrays. They use the same
redaction and size limits and follow the selected appliance filter.

To check whether SUBACK distinguishes real devices from nonexistent topics, call
`holabrain.mqtt_subscription_probe` with `config_entry_id`. This administrator action
generates a nonnumeric `holabrain-probe-...` ID under the Midea topic, subscribes through
the active connection for up to three seconds, and removes it afterward. The response
reports `accepted`, `rejected`, `timeout` or a connection change; concurrent probes return
`busy`. It sends no publications. Acceptance proves subscription permission, not the
existence of a device or publisher.

`holabrain.mqtt_publish` requires an account, `topic` and `payload`. Choose a known topic
from `debug_info` or enter a valid custom topic; broker ACLs still apply. JSON mode
normalizes JSON, while `payload_format: text` preserves exact UTF-8 bytes, including an
empty message. The limit is 64 KiB; topics allow up to 1024 UTF-8 bytes without NUL,
`+` or `#`. QoS defaults to 0 and retain to false. Retain stores the message at the broker.
Only one send may wait per account, for at most 10 seconds, through the active client.
QoS 0 confirms a network write; QoS 1/2 confirms the broker handshake. A disconnect or
timeout means unknown delivery; the integration does not retry or invent a device state.

## 2. Enable debug logs

Diagnostics show the current state. A log shows the sequence that led to it — needed for
"the command does nothing", "it goes unavailable at night", sign-in and push problems.

### The quick way

**Settings → Devices & services → HolaBrain → ⋮ → Enable debug logging**, reproduce the
problem, then **⋮ → Disable debug logging**. Home Assistant downloads the relevant log
automatically when logging is turned off, and the integration is reloaded on both switches,
so the log covers a clean setup.

### With `configuration.yaml`

Use this when you need the log to survive a restart — a problem that only shows up during
startup, for instance:

```yaml
logger:
  default: warning
  logs:
    custom_components.holabrain: debug
    # httpx logs every request URL at info, and a device URL ends with the appliance id.
    # Quieting it keeps that id out of a log you are about to attach to an issue.
    httpx: warning
```

Restart Home Assistant. One entry covers the whole integration, including the `aiodollin`
cloud client underneath it. The log is at `config/home-assistant.log` (and the previous run
is kept as `home-assistant.log.1`); it is also readable in the UI under
**Settings → System → Logs → Load full logs**.

Turn it back off when you are done — debug logging is verbose and the file grows quickly.

### What debug actually records

The integration's own debug lines are its *decisions*, not your data:

- every cloud request as `path -> HTTP status in N ms`, with the appliance id replaced by
  the same pseudonym the diagnostics dump uses, so a log and a dump can be read together;
- the business code and message behind any non-success answer — the one thing a report needs
  and the error text alone never carries;
- which command dialect and signature each appliance was given, and the `thingProtocol` it
  was decided from;
- which authentication branch ran — token replaced, session reclaimed under the cool-down,
  or credentials refused — and how much of the re-login budget is left;
- push connect, disconnect and re-subscribe.

Request and response bodies are **not** logged at any level. When a mapping question needs
one, the redacted status payload in the diagnostics dump is the thing to attach.

Nothing sensitive is written by the integration itself, but the `httpx` line above matters:
that library is not ours and it prints full URLs.

### Reading and trimming it

Take the window around the problem, not the whole file: a minute before the action you
performed through to a minute after. Debug lines are not redacted the way diagnostics are —
they can carry appliance ids and cloud payloads — so skim what you paste and replace anything
identifying with `...`.

## 3. Find your appliance's model and type

Three places, in order of convenience:

1. **Device page** — Settings → Devices & services → HolaBrain → your appliance. The **Model**
   shown there *is* the `sn8` code; the firmware version is next to it.
2. **Diagnostics** — `device_type` and `model` in the appliance's block. The only way to get
   both, and the only way for an appliance the integration does not support yet, since that
   one has no device page.
3. **The repair issue** — an unsupported appliance raises a notice under
   **Settings → Devices & services → Repairs** that names the type and model directly.

If the appliance is not on the account at all, **Configure → Add an appliance** lists what
answered on the local network with its model code, without signing in
([accounts.md](accounts.md)).

## 4. Reporting an appliance for the compatibility list

Use the
[**Appliance support** issue form](https://github.com/dzerik/holabrain-ha/issues/new?template=device_support.yml)
and include:

- **Brand and marketing name** as printed on the appliance, plus its category.
- **Type and model** (`0xE1` / `760EY179`).
- **Versions** — integration version (Settings → Devices & services → HolaBrain, or
  `manifest.json`) and Home Assistant version.
- **The diagnostics JSON**, attached as a file.
- **What you actually checked**, against the list in
  [hcl.md](hcl.md#what-a-category-needs-to-be-marked-verified):
  which readings match the appliance's own display, which controls take effect on the
  hardware, whether push updates arrive. Partial results are welcome — say what you tried and
  what you did not, and the entry is recorded with exactly that scope.
- **What was wrong**, specifically: an entity that is missing, a value that is off by a
  factor, a control the appliance ignores. A screenshot of the entity next to the appliance's
  display settles a scaling question in one image.
- **Debug logs** only if a command is being ignored or the connection drops — trimmed as
  above.

Reproducing a status reading is easiest while the appliance is doing something: run a short
programme and download the diagnostics mid-cycle, so the `status` block is not just an idle
snapshot.

## What not to attach

Not in an issue, not in a comment, not "temporarily so you can test":

- **Your account password, or the account itself.** No problem in this integration needs it,
  and it is never asked for.
- **Access, refresh or session tokens**, in full or in part.
- **The push channel's certificate or private key.**
- **The appliance's full serial number** — the model code is what identifies the product; the
  serial identifies your unit.
- **Screenshots or logs containing your email, phone number or address.**
- **MAC address, BSSID, Wi-Fi network name or password.** The BSSID field in the config flow
  is for pairing only and never needs to leave your setup.
- **Raw, unredacted cloud responses** captured outside this integration. If you have them, say
  which field you are asking about rather than pasting the payload.

The diagnostics dump has all of that removed already, which is exactly why it is the file to
attach. If you believe you have found a way in which it does not, report it privately through
[Security → Report a vulnerability](https://github.com/dzerik/holabrain-ha/security/advisories/new)
rather than in a public issue — see [SECURITY.md](../SECURITY.md).
