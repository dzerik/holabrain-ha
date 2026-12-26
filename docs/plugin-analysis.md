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
