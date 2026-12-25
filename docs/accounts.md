# One account, one session

The cloud keeps a **single live session per account**. Signing in anywhere invalidates the
session that was active before it: the previous token starts failing every request with
*"unusual activity on your account"*.

That is a property of the service, not of this integration, and it has a practical
consequence: **Home Assistant and the vendor's mobile app share one slot.** Whoever signed in
last owns it.

## The short version

| Action | Signs the mobile app out? |
|---|---|
| Reading status (sensors, states, the panel, the card) | **No** |
| Restarting Home Assistant | No |
| Sending a command while Home Assistant owns the session | No |
| Sending a command while the *app* owns the session | Yes — the session is taken back |
| **Scan for appliances** (option flow, panel button, `holabrain.scan_devices`) | **Yes, always** |
| **Add an appliance** (claiming one) | **Yes** |
| **Refresh now** (account device) | **Yes** — that is what you are asking for |
| **Refresh token** (account device, `holabrain.refresh_token`) | **Yes** — a login claims the session |
| Reading consumption figures (exclusive mode, after a wash) | **Yes**, once per cycle |

## Choosing who wins: cooperative or exclusive

There is no way to share the session, only a choice about who wins — so the integration asks
instead of deciding for you. The account device carries a **Exclusive mode** switch and a
**Refresh now** button.

**Cooperative (the default).** The integration never spends an account request on its own
initiative. The SSE stream stays closed. MQTT uses its own certificate and can deliver
status without touching the account session. Consumption figures are fetched once at
start-up and then only when you ask. The mobile app keeps working normally. If MQTT stops
delivering status, press **Refresh now** to request a fresh reading.

**Exclusive.** Home Assistant acts as the primary client. It polls when MQTT status is
stale, re-reads consumption figures after every wash and reclaims the session when something
else takes it. Expect the mobile app to be signed out repeatedly. Choose this if Home
Assistant is where you actually control the appliances.

On supported EU accounts, an SSE stream also listens for device updates. It uses the
current session and waits for normal account operations to replace a rejected session.
SSE status can follow a read initiated by Home Assistant, so receiving one leaves the
HTTP schedule unchanged. Returning to cooperative mode stops the stream and its retries.

Your own actions are never withheld in either mode. Sending a command, pressing **Refresh
now**, scanning for appliances — all of those work the same either way, because the point of
cooperative mode is to stop the *integration* from taking the session, not to stop you.

Switching to cooperative mode stops an automatic poll or consumption fetch already in
progress, including any pending retry or sign-in. The refresh button still requests a
fresh reading and consumption figures. Switching modes takes effect without a reload.

### Renewing the push certificate

Exclusive mode requests a new MQTT certificate before the active one expires. The
integration keeps the old connection open until the broker accepts the replacement and
acknowledges the subscriptions for all current appliances. An inventory scan updates both
connections during renewal. At the switch, Home Assistant applies status received by the
replacement and keeps newer updates to the same fields. If the attempt fails, Home
Assistant discards the candidate and retries with a delay of one minute to one hour.
Whether the provider invalidates the old certificate when it creates a new one still
needs verification against the real cloud.

In cooperative mode Home Assistant defers automatic renewal. To request a new certificate,
reload the HolaBrain entry under **Settings → Devices & services**. Reloading may reclaim
the account session. The account diagnostics show the certificate expiry and the result
of the last attempt.

## What the integration does about it

- **It stops needing the account at all while things are quiet.** Status arrives over the push
  channel, which authenticates with its own certificate and is completely unaffected by who
  owns the account session. While push is delivering — and an idle appliance still sends
  heartbeats — the periodic status poll is skipped. Exclusive mode can also use the account
  session for certificate renewal, consumption data and recovery when push goes silent.
- **It reuses its session.** The token is stored, so restarting Home Assistant does not log
  you out of the app.
- **It does not fight for the session.** When the app takes it over, the integration reclaims
  it once. If the app takes it again straight away, the integration waits — one minute, then
  five, then fifteen — instead of stealing it back on every poll. Two clients logging each
  other out in a loop would leave both unusable.
- **It recovers on its own.** Once the app is idle, the next cycle picks the session back up.
  No reconfiguration is needed.

## Adding an appliance to the account

**Settings → Devices & services → HolaBrain → Configure → Add an appliance.**

Home Assistant looks for appliances on your local network first. They answer a broadcast with
their own serial, model and category — no account, no typing a code off a label — and because
the id they report is the one the account uses, appliances that are **already added are left
out of the list**. The search itself needs no session and disturbs nothing.

**Claiming one only works in a narrow window**, and it is worth knowing which: an appliance
offers itself to the cloud right after the mobile app has joined it to Wi-Fi. Outside that
window the cloud knows the appliance but will not hand it over.

Pressing the appliance's pairing button does **not** reopen that window — it clears the Wi-Fi
settings and takes the appliance off the network entirely, so the cloud can no longer see it
at all. This was verified on hardware: on the network the appliance answered "known, not
offering itself"; the moment the button was pressed it vanished from the network and the cloud
reported it as offline.

So the realistic case for this step is an appliance the mobile app has just set up but failed
to add — which does happen. In every other case, add it in the mobile app; Home Assistant will
pick it up on the next scan.

The Wi-Fi BSSID and password are optional and only needed if a claim is refused. The BSSID is
the **MAC address of your router's radio** (`a4:2b:b0:11:22:33`), not the network name.

What it cannot do: **join an appliance to Wi-Fi in the first place.** Those credentials travel
over a short-range radio link between the appliance and a phone — there is no cloud path for
them, by design. A brand-new appliance still has to be set up once with the mobile app; after
that Home Assistant can claim it.

Errors are specific on purpose: *nothing answered on the network* means the appliance is off
or on another network, *not offering itself* means it must be added in the app, and *serial
unknown* means the cloud has never seen this appliance. Three different problems, three
different things to do — see
[troubleshooting.md](troubleshooting.md#add-an-appliance-cannot-find-or-claim-my-appliance).

### Renaming and removing

`holabrain.rename_device` renames the appliance in the account itself, so the vendor app sees
the new name too. (To change only the Home Assistant name, use the device page — that never
touches the account.)

`holabrain.unbind_device` removes it — irreversibly from Home Assistant's side, since putting
it back needs the appliance's own pairing button, so the service refuses unless called with
`confirm: true`.

## Re-reading the account

Reading the account list is the one thing that always needs the session, so it is never done
automatically. Scan when you have actually paired something:

- **Settings → Devices & services → HolaBrain → Configure → Scan for appliances** — shows the
  warning first and reports what it found.
- **The panel** has the same action in its header, behind the same confirmation.
- **`holabrain.scan_devices`** service, for automations.

Each of them signs the mobile app out. Everything else — readings, controls — does not. For
the same reason, **do not put a scan on a timer**: it will sign the app out on that timer.

## What you will notice

- Monitoring is unaffected: readings keep updating through the push channel even while the app
  owns the session.
- Sending a command from Home Assistant while the app holds the session takes the session
  back, so the app will ask you to sign in again.
- If the app takes the session repeatedly, Home Assistant waits it out and picks the session
  up on a later cycle.
- If you want both at once, use a **separate account** for Home Assistant and share the
  appliances with it, if the vendor app offers sharing. That is the only way to have the app
  and Home Assistant both fully live at the same time.

## Related

- Entities go `unavailable` rather than showing stale values while the session is lost —
  [troubleshooting.md](troubleshooting.md#unavailable-entities-and-outages).
- If the password itself changes, Home Assistant asks you to re-authenticate instead of
  retrying blindly.
- [capabilities.md](capabilities.md) — what the integration reads when it does use the account.
