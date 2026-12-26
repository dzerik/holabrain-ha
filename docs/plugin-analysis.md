# Offline plugin analysis

Run from the repository root in the [development environment](../CONTRIBUTING.md#development-environment).
The analyzer parses unpacked JavaScript with Tree-sitter. It runs locally, never executes
the bundle, and makes no requests to the appliance or cloud. Its dependencies stay in the
development environment.

## Save a baseline

Point the CLI at a collection of category directories such as `0xE1/`, or directly at one
directory containing `index.android.bundle` and an optional `app.json`. Use a new output
name each time. The CLI refuses to overwrite an existing file.

```bash
mkdir -p build/plugin-analysis
python -m scripts.analyze_plugins /path/to/plugins --json build/plugin-analysis/before.json
python -m scripts.analyze_plugins /path/to/plugins/0xE1 --details
```

The report includes the bundle SHA-256, version, first use of each field (line and UTF-8
byte column, both one-based), Metro module number when available, and dimensions, frame rate
and layer count of recognized embedded Lottie compositions. It omits source, payload values
and assets. Weex directories are listed as skipped. Binary bundles and parse errors stop
analysis.

## Check a finding

- `status` covers reads from objects such as `deviceStatus` and `mqtt`. Some are values
  computed by the app. For example, a displayed `remainTime` may combine two wire fields.
- `command` covers candidate keys in `instruction` and `sendDeviceCommands` payloads.
  A filter can still drop a key before transmission.
- `config` covers observed `sn8Config` table names.
- `unmapped` compares names against `registry.referenced_keys()`. The registry combines
  reads, guards and commands. An unmatched name can still occur in a category module.
  Use `--details` to see matching Python string literals, including timer fields such as
  `orderTime`. Computed names can escape both searches.

If a folder and its manifest disagree, inspect the package first. Registry comparison
stays disabled until you explicitly select a category for that one directory.

```bash
python -m scripts.analyze_plugins /path/to/plugins/0xB1 --category 0xB1 --details
python -m scripts.analyze_plugins /path/to/plugins/0xDB --diagnostics /path/to/device.json
```

Use a local [HA diagnostics export](diagnostics.md) with one matching appliance. Only field
names common to the plugin and the cached status are added to `observed`. Check the model,
freshness and operating state separately. Matching a key does not establish writability.

## Compare versions

```bash
python -m scripts.analyze_plugins /path/to/updated/plugins \
  --compare build/plugin-analysis/before.json --json build/plugin-analysis/after.json
```

Compare the same directory scope. The diff tracks package identifiers and field names
by role. Moving a module or changing the registry alone produces no field changes.
Renamed variables, computed properties and indirect calls can change what the analyzer
recognizes. The unresolved count covers calls to `sendDeviceCommands` with no identifiable
keys. Inspect the original sites before drawing conclusions about firmware or support.

## State machines

The separate `plugin_fsm` command reads only the supplied plugin files. It does
not import HA, use the device registry, execute plugin code or contact a service.
Supply a single category per report. You can combine an unpacked React Native or
Weex folder with a Lua codec, or inspect a single `.js`, `.bundle` or `.lua` file.
Use a new output directory for each run.

```bash
python -m scripts.plugin_fsm /path/to/0xE1 /path/to/dishwasher.lua --out build/fsm/0xE1
python -m scripts.plugin_fsm /path/to/0xDB --out build/fsm/0xDB
```

Open `report.md` for the diagrams and references. Each `.mmd` file covers one
state variable, such as the main status or cycle phase. For an optional self-contained
HTML explorer, install Mermaid CLI (`mmdc`) locally and run the following command.
Use `--puppeteer browser.json` if Mermaid CLI needs a local browser configuration.

```bash
python -m scripts.plugin_fsm.viewer build/fsm/0xE1 build/fsm/0xDB --out build/fsm/index.html
```

### Reading graph.json

- `sources` identifies input files by name and SHA-256. A location (`at`) has
  one-based line and UTF-8 byte column, plus the Metro module ID when available.
- `states` groups labels by source and variable. A code in a lookup table or
  an equality test is evidence for a value. Its position in the table implies no edge.
- `rules` describes local predicates and decoder mappings. Priority rules follow
  source order. The fallback runs if none match. Nested overrides can be unreachable
  under earlier conditions. Conditions can omit enclosing guards.
- `transitions` records a source, event, guard, command, ordered local writes
  and final predicted target where recoverable. A missing endpoint is `null`.
  A question mark in a command marks a computed field. Filtering can change a payload.

The analyzer recognizes selected JS comparisons and assignments, Metro enum tables,
ternary reducers and switch handlers, plus Lua equality branches and literal mappings.
Names stay separate across source files. A codec can describe a family of devices.
No model-specific availability or physical transition is inferred. Indirect calls,
dynamic lookups, asynchronous callbacks, other reducers and unsupported syntax can
leave gaps. Compare traces from the same appliance before promoting any finding
to a device rule.

### Following callbacks and replaying events

In the HTML viewer, pick a group with local transitions and open **Симулятор**.
Choose an initial state. The toggles supply synthetic inputs, including connectivity,
door state and lock state when recognized. Changing them recalculates shortest paths
from the current state with those inputs held fixed. **Назад** undoes a step.
A confirmation path represents pressing the control and accepting the dialog.

The viewer interprets a restricted set of data operations. It never evaluates
the vendor's JavaScript. Unknown endpoints, missing required inputs and unsupported
guard expressions block a simulated step. A reachable path describes the app's
local updates. A delayed response, an asynchronous check or a device rejection
can change the outcome.

For supported status classifiers, open **Сверить с показаниями прибора** and
enter the raw fields of one complete observation. The viewer reports the first
missing input required by the selected branch. A fallback can disagree with HA
when a frame contains an unexpected combination of values.

Additional evidence in the JSON report includes the following fields.

- `path` traces a direct press, a helper call or a matched modal setter and
  confirmation callback in the same component. Unresolved handlers keep a null source.
- `checks` records supported shared-button predicates located through the Metro
  dependency list. A true `bypass` applies only at that call site. Platform-specific
  network checks, side effects and arbitrary wrappers may remain unresolved.
- `order` preserves the order of local writes and the send call. An intermediate
  write is visible in the history and does not create an additional user action.
- `predicate` is a data-only tree for numeric comparisons, boolean combinations
  and membership tests against a unique literal code table. A missing field or
  unknown operation leaves the comparison unresolved.
