// Babel reads original bytes. Only Wakaru's module boundaries cross the temporary directory.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parse } from "@babel/parser";
import babel from "@babel/traverse";
import { parameters, property } from "./parameters.mjs";

const digest = (bytes) => createHash("sha256").update(bytes).digest("hex");
const binary = fileURLToPath(new URL("node_modules/@wakaru/cli/bin/wakaru", import.meta.url));
const hasBridge = (bytes) => bytes.includes("luaControl") || bytes.includes("luaQuery");

function boundaries(bytes) {
  const temp = mkdtempSync(join(tmpdir(), "holabrain-weex-"));
  try {
    writeFileSync(join(temp, "screen.js"), bytes);
    execFileSync(
      process.execPath,
      [binary, "screen.js", "--unpack=strict", "--raw", "--provenance", "-o", "out"],
      { cwd: temp, timeout: 30000, stdio: "ignore" },
    );
    const report = JSON.parse(readFileSync(join(temp, "out", "provenance.json"), "utf8"));
    if (!/^webpack/.test(report.format)) return null;
    const ranges = new Map();
    for (const [name, data] of Object.entries(report.modules)) {
      const match = /^module-(\d+)\.js$/.exec(name);
      const id = match ? Number(match[1]) : name === "entry.js" ? "entry" : null;
      if (id === null || data.ranges.length !== 1) return null;
      const [[start, end]] = data.ranges;
      if (!(0 <= start && start < end && end <= bytes.length)) return null;
      ranges.set(id, { start, end, bytes: bytes.subarray(start, end) });
    }
    return { format: report.format, ranges };
  } catch (error) {
    // A plain script may have no webpack wrapper. Check the original AST instead.
    if (error.code === "ETIMEDOUT") throw error;
    return null;
  } finally {
    rmSync(temp, { recursive: true, force: true });
  }
}

function parseUnit(unit, id) {
  const code = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(unit.bytes);
  const wrapped = id !== null;
  const tree = parse(wrapped ? "(" + code + ")" : code, {
    sourceType: "unambiguous",
    allowReturnOutsideFunction: true,
    sourceFilename: String(id),
  });
  let root;
  babel.default(tree, {
    Program(p) {
      root = wrapped ? p.get("body.0.expression") : p;
      p.stop();
    },
  });
  const offset = (pos) => unit.start + Buffer.byteLength(code.slice(0, pos - Number(wrapped)));
  return { root, offset, id };
}

function inspect(bytes, file) {
  const layout = boundaries(bytes);
  const ranges = layout?.ranges ?? new Map([[null, { bytes, start: 0, end: bytes.length }]]);
  const parsed = new Map();
  function load(id) {
    if (!ranges.has(id)) return;
    if (!parsed.has(id)) parsed.set(id, parseUnit(ranges.get(id), id));
    return parsed.get(id);
  }
  const lines = [0];
  for (let i = bytes.indexOf(10); i !== -1; i = bytes.indexOf(10, i + 1)) lines.push(i + 1);
  function location(path) {
    const name = path.node.loc.filename;
    const unit = load(name === "null" ? null : name === "entry" ? name : Number(name));
    const start = unit.offset(path.node.start),
      end = unit.offset(path.node.end);
    let lo = 0,
      hi = lines.length;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (lines[mid] <= start) lo = mid;
      else hi = mid;
    }
    return { module: unit.id, start, end, line: lo + 1, column: start - lines[lo] + 1 };
  }
  const calls = [];
  for (const [id, range] of ranges) {
    if (!hasBridge(range.bytes)) continue;
    const unit = load(id);
    const hash = digest(range.bytes);
    function visit(path) {
      const callee = path.node.callee;
      const action = property(callee);
      if (!["luaControl", "luaQuery"].includes(action)) return;
      const site = { file, ...location(path) };
      const params = parameters(path, load, location);
      // A repeated module may import different dictionaries on another screen.
      const key = JSON.stringify([hash, site.start - range.start, action, params]);
      calls.push({ key, action, ...params, site });
    }
    unit.root.traverse({ CallExpression: visit, OptionalCallExpression: visit });
  }
  return { format: layout?.format ?? "script", calls };
}

export function catalogue(inputs) {
  const files = [],
    commands = new Map();
  for (const { file, path } of inputs) {
    const bytes = readFileSync(path);
    const info = { file, sha256: digest(bytes), format: "no-marker" };
    files.push(info);
    if (!hasBridge(bytes)) continue;
    try {
      const { format, calls } = inspect(bytes, file);
      info.format = format;
      for (const { key, site, ...cmd } of calls) {
        if (!commands.has(key)) commands.set(key, { ...cmd, sites: [] });
        commands.get(key).sites.push(site);
      }
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      info.format = "parse-error";
    }
  }
  return { files, commands: [...commands.values()] };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const inputs = JSON.parse(readFileSync(0, "utf8"));
  process.stdout.write(JSON.stringify(catalogue(inputs)));
}
