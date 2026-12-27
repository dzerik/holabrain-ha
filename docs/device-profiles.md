# Generating a device profile

The offline compiler turns local evidence into a reviewable device description, a
Home Assistant manifest and a Lovelace card. It never signs in, sends commands or
changes the running integration. Work from the repository root with the
[development dependencies](../CONTRIBUTING.md#development-environment) installed.
Use a new output directory for each run.

## Try a complete synthetic example

```bash
python -m scripts.device_profiles build \
  --trace docs/examples/profile-trace.json \
  --entities docs/examples/profile-entities.json --out build/demo
python -m scripts.device_profiles check build/demo/profile.json
```

Open `build/demo/index.html`. The example exercises sensors, a binary sensor, a
number, a switch and a select. Its evidence and IDs are fictional. Never install
the example on a device.

Open the [offline simulator](profile-simulator.md) to review inferred domains,
cross-channel links, derived values and command templates. Use a package with
local transitions for step-by-step replay. The synthetic trace above demonstrates
direct controls only.

## Collect evidence

Use an unpacked React Native or Weex package, local Lua codecs, existing
[analysis graphs](plugin-analysis.md), capability dictionaries or downloaded HA
diagnostics. Every input except the selected sources and output path is optional
when the device type can be inferred.

```bash
python -m scripts.device_profiles build --type 0xE1 --model 760EY179 \
  --plugin /path/to/0xE1 --codec /path/to/T_0000_E1_5.lua \
  --diagnostics /path/to/device.json --cloud /path/to/capabilities.json \
  --out build/e1
```

- `--graph` accepts a graph directory or its JSON file. When you supply the
  original bundle or codec, its digest must match. A type-only package produces
  `ha.draft.json`. Use the eight-character model from the device for installation.
- `--diagnostics` accepts one device or an account with exactly one matching
  device. Use `--subtype` and `--protocol` to narrow the match. Repeat the flag
  for more observations. Prefer a single-device download.
- [Learn from HA journals](profile-learning.md) with one `--journal` per
  independent recording. Use account diagnostics for automatic device matching
  or pass the precise pseudonym with `--device-ref`. Journal observations can
  discover sensors and correlate commands but never authorize controls.
- `--cloud` accepts a module list, a response containing `module` and optional
  `sn8Config.moduleParams`, or a cached capability profile. Check the source
  model before importing a bare list. Conflicting definitions require review.
- Parsing is static by default. To run isolated synthetic experiments, see the
  [JS setup](profile-js.md) and [Lua setup](profile-lua.md). Add `--probe-js`
  or `--lua-engine build/lua-engine` with the original inputs. Alternatively,
  pass each previously generated report with `--probe`. The compiler verifies
  its source digest. Unsupported environments fail closed.
- Keep diagnostics and reports local. The compiler drops status samples and
  filters identifier keys, but arbitrary labels, options, guard conditions and
  plugin metadata can still contain private information.

## Interpret the results

Open **Экраны** (Screens) in `index.html` to browse the original screen and
group names, programs and options. Search by label, code or field name. A field
button opens the matching property and its evidence. A caption in another
language carries its locale tag. Without a package, existing profiles still
open with the metadata they contain.

The compiler reads Metro labels and statically linked Weex screens from the
same package as the graph. Keep the original subdirectories intact when
using `--graph`. The `interface` section stores short labels and source
coordinates. A program shared by several keys keeps each binding. The same
group, code and translations count once in the audit. An unbound title alone
cannot create a property, declare supported modes or change a write guard.

For a localized card, pass `--locale ru` to `build` or `dashboard`. Only a
unique field title in that exact language replaces a tile title. Switching
languages inside the screen browser changes the view only.

`profile.json` schema 1 holds the type, model, subtype and protocol, source
digests, property evidence, capability tables, command groups and a partial
state machine. Keys prefixed with `lua.` belong to a separate codec namespace.
A local UI transition describes application behavior. The firmware can still
reject a requested change. Some names represent only internal screen state.

| Evidence level | Supported conclusion |
| --- | --- |
| discovered | A parser found a reference |
| described | A declaration or capability describes it |
| reproduced | A synthetic experiment observed a read or effect |
| observed | A device snapshot contained the field |
| confirmed | A supplied trace demonstrates every allowed direct command code |

Use [the trace example](examples/profile-trace.json) to prepare `--trace`.
Supply the complete matching identity. Declare boolean polarity, enum codes,
units, numeric ranges and any required equality conditions in `definitions`.
For each command supply the real status immediately before it, one string-valued
instruction, explicit acceptance and a changed status from HTTP or SSE.
Exclude unrelated changes, optimistic echoes and failed operations. The tool
cannot verify the origin of a supplied trace. Only bounded direct writes to the
same field qualify, with at most 256 numeric steps including endpoints.
Multi-field programs, timers, native appliances and inferred interlocks need
manual review.

## Compare independently

```bash
python -m scripts.device_profiles check build/e1/profile.json \
  --registry --out build/e1/audit.json
python -m scripts.device_profiles check build/new/profile.json \
  --against build/e1/profile.json
```

For `check`, only `--registry` loads HA. Review missing and extra names, descriptor gaps,
state rules and guards separately. A matching name alone proves no command
semantics. A null reference means there is no hand-written category. Comparing
two versions requires identical device identity. Differences are informational.
Malformed input fails the command.

## Install a reviewed profile

For observed fields only, [generate an installation package](profile-generation.md).
The `generate` command loads HA locally to exclude built-in keys, check each
manifest and create a review page. The following steps describe the broader
`build` output, which also allows pending keys.

1. Inspect `ha.json` locally. Treat its verified codes as trusted control
   configuration. Copy only this file into `config/holabrain_profiles/` under
   a unique name such as `0xE1-760EY179.json`. Keep one manifest per scope.
2. Reload the HolaBrain entry. Type, model and subtype must match exactly.
   A null subtype matches only a missing subtype. Exact protocol wins over a
   read-only fallback with null protocol. Built-in keys take precedence.
   HA waits for a live scalar value. Pending keys can become read-only sensors.
   Controls also check guards and known codes before sending.
3. Bind actual HA IDs in `index.html` or use the
   [Lovelace export guide](profile-dashboard.md). With no bindings, `card.json`
   contains instructions. No tile sends a command on an icon tap.
4. To disable the profile, remove its manifest and reload the entry. HA never
   executes plugin code or requires the analysis dependencies.
