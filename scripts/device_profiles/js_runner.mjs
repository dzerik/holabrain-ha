// Mounted as /probe.mjs by js_probe.py. The OS sandbox also covers parsing.
import { readFileSync } from "node:fs";
import vm from "node:vm";
import babel from "/babel.cjs";

const options = JSON.parse(process.argv[2]);
const input = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(readFileSync(0));
const root = babel.parse(input, { sourceType: "unambiguous", attachComment: false }).program;
const senders = ["sendDeviceCommands", "sendDeviceDelayCommands", "luaControl"];
const functions = new Set(["FunctionExpression", "ArrowFunctionExpression", "FunctionDeclaration", "ObjectMethod"]);
const containers = ["deviceStatus", "deviceDetail", "state"];
const candidates = [];
const schema = new Set();
let format = "script";

function member(node) {
  if (node?.type !== "MemberExpression" && node?.type !== "OptionalMemberExpression") return;
  return node.computed ? node.property.value : node.property.name;
}

// Capture the *path*, never evaluate initializers from an enclosing module.
// E.g. U=ctx.state, P=U.machineStatus in a React component enclosing a handler.
function binding(expr, aliases) {
  const name = member(expr);
  if (containers.includes(name)) return "";
  if (expr?.type === "Identifier") return aliases[expr.name];
  if (name && binding(expr.object, aliases) === "") return name;
}

function walk(node, scope, module = null) {
  if (!node?.type) return;
  if (node.type === "CallExpression") {
    const [factory, id] = node.arguments;
    if (node.callee.name === "__d" && functions.has(factory?.type) && id?.type === "NumericLiteral") {
      format = "metro";
      walk(factory, null, id.value);
      return;
    }
    const table = factory?.elements;
    if (functions.has(node.callee.type) && table?.some((entry) => functions.has(entry?.type))) {
      format = "webpack";
      table.forEach((entry, index) => walk(entry, null, index));
      return;
    }
  }
  if (options.module !== null && module !== null && module !== options.module) return;
  if (node.type === "ObjectProperty" && node.value.type === "ObjectExpression") {
    const key = node.key.name ?? node.key.value;
    if (key && node.value.properties.some((p) => p.key?.name === "key" && p.value?.value === key)) {
      schema.add(key);
    }
  }
  if (functions.has(node.type)) {
    if (node.type === "ObjectMethod" && (node.computed || node.kind !== "method")) return;
    if (scope && node.type === "FunctionDeclaration" && node.params.length === 3 &&
        node.end - node.start < 512 && input.slice(node.start, node.end).includes("Object.defineProperty(")) {
      scope.aliases[node.id.name] = -1;
    }
    const factory = module !== null && !scope;
    const aliases = Object.create(scope?.aliases ?? null);
    for (const param of node.params) {
      if (param.type === "Identifier") aliases[param.name] = undefined;
    }
    scope = { node, module, aliases, cases: new Set(), keys: new Set(), writes: false, reads: false };
    if (!factory && node.end - node.start <= 16000) candidates.push(scope);
  }
  if (scope) {
    if (node.type === "VariableDeclarator" && node.id.type === "Identifier") {
      scope.aliases[node.id.name] = binding(node.init, scope.aliases);
    }
    const name = member(node);
    if (name === "key" && member(node.object)) scope.keys.add(member(node.object));
    if (node.type === "SwitchStatement" && member(node.discriminant?.left) === "prev" &&
        member(node.discriminant?.right) === "next") scope.steps = true;
    if (senders.includes(name) || (node.type === "CallExpression" && senders.includes(node.callee.name))) {
      scope.writes = true;
    }
    if (name === "deviceStatus" || name === "deviceDetail" || node.object?.name === "state") {
      scope.reads = true;
    }
    if (node.type === "SwitchCase" || node.type === "BinaryExpression") {
      for (const value of [node.test, node.left, node.right]) {
        const trial = member(value) ?? value?.value;
        if ((typeof trial === "string" && trial.length <= 32) || Number.isFinite(trial)) {
          scope.cases.add(trial);
        }
      }
    }
  }
  for (const child of Object.values(node)) {
    if (Array.isArray(child)) {
      for (const item of child) walk(item, scope, module);
    } else if (child?.type) {
      walk(child, scope, module);
    }
  }
}

// This function is compiled INSIDE each fresh context. No Node objects or
// callbacks cross into it. vm limits one attempt, bubblewrap isolates Node.
function setup(aliases, senders, containers, fields, stateArg, steps) {
  const reads = new Set();
  const writes = new Set();
  let failed = false;
  const state = new Proxy({}, {
    get(target, key) {
      if (containers.includes(key)) return state;
      if (typeof key !== "string" || key in target) return target[key];
      reads.add(key);
      return key === changed ? alternative : 0;
    },
    getOwnPropertyDescriptor(target, key) {
      // Presence tests are not value reads.
      return { configurable: true, enumerable: true };
    },
  });
  const noop = () => {};
  const memory = new Map();
  const storage = {
    getItem: async (key) => memory.get(key) ?? null,
    setItem: async (key, value) => memory.set(key, value),
    removeItem: async (key) => memory.delete(key),
  };
  const globals = {
    fetch: async () => ({ ok: false, status: 503, json: async () => ({}) }),
    localStorage: storage, AsyncStorage: storage, storage, state,
    console: { log: noop, warn: noop, error: noop },
  };
  function send(name) {
    return (...args) => {
      const obj = (v) => v && typeof v === "object" && v !== state && !Array.isArray(v);
      const data = name === "luaControl" ? args[0]?.params : args.slice(0, 2).find(obj);
      if (obj(data)) for (const key of Object.keys(data)) writes.add(key);
      return Promise.resolve({});
    };
  }
  // Imported modules, Redux dispatch and UI callbacks are inert. Only explicit
  // command sinks above count as writes. No attempt is made to load dependencies.
  const adapter = new Proxy(() => adapter, {
    get(target, key) {
      if (key === Symbol.toPrimitive) return () => 0;
      if (key === "then") return undefined;
      if (key === "isDemo") return false;
      if (fields.includes(key)) return { key, map: (value) => value, value: adapter };
      if (containers.includes(key)) return state;
      if (senders.includes(key)) return send(key);
      if (key in storage) return storage[key];
      if (key === "MACHINE_STATUE_LIST" || key === "MACHINE_STATUS_LIST") {
        return new Proxy({}, { get: (_, property) => property });
      }
      if (key === "filterCommandOption") return (_, payload) => payload;
      if (key === "requireModule") return (name) => name === "storage" ? storage : adapter;
      return adapter;
    },
  });
  const scope = new Proxy(Object.create(null), {
    has: (_, key) => typeof key === "string" && (Object.hasOwn(globals, key) || !(key in globalThis)),
    get(target, key) {
      if (key === Symbol.unscopables) return;
      if (Object.hasOwn(target, key)) return target[key];
      if (Object.hasOwn(globals, key)) return globals[key];
      if (senders.includes(key)) return send(key);
      if (aliases[key] === -1) return (obj, k, v) => Object.assign(obj, { [k]: v });
      if (Object.hasOwn(aliases, key)) return aliases[key] ? state[aliases[key]] : state;
      return adapter;
    },
  });
  return {
    scope,
    call(fn) {
      try {
        // A transpiled regenerator callback starts at step 0. Only follow
        // transitions requested by the callback itself.
        if (steps) {
          const step = { next: 0, stop() { this.next = "end"; } };
          for (let n = 0; n < 16 && Number.isInteger(step.next); n++) {
            const before = step.next;
            step.sent = fn.call(adapter, step);
            if (before === step.next) break;
          }
          return;
        }
        const result = fn.call(adapter, stateArg ? state : adapter, adapter, adapter, adapter);
        if (result instanceof Promise) result.catch(() => { failed = true; });
      } catch {
        failed = true;
      }
    },
    report: () => JSON.stringify([[...reads], [...writes], failed]),
  };
}

const report = new vm.Script("probe.report()");
const results = { format: "", handlers: [], runs: 0, failed: 0 };
function run(script, changed = null, alternative = null) {
  results.runs++;
  try {
    const context = vm.createContext({ changed, alternative }, {
      codeGeneration: { strings: false, wasm: false }, microtaskMode: "afterEvaluate",
    });
    script.runInContext(context, { timeout: 40 });
    const output = report.runInContext(context, { timeout: 40 });
    if (typeof output !== "string") throw new Error();
    const [reads, writes, failed] = JSON.parse(output);
    if (failed) results.failed++;
    return { reads, writes, failed };
  } catch {
    results.failed++;
    return { reads: [], writes: [], failed: true };
  }
}

function inspect(candidate) {
  const { node, module, cases, aliases } = candidate;
  const offset = Buffer.byteLength(input.slice(0, node.start));
  const captured = Object.create(null);
  for (const name in aliases) if (aliases[name] !== undefined) captured[name] = aliases[name];
  const fields = [...candidate.keys].filter((key) => schema.has(key));
  const args = [captured, senders, containers, fields, node.params[0]?.name === "state",
    Boolean(candidate.steps)].map((v) => JSON.stringify(v));
  const body = node.type === "ObjectMethod"
    ? (node.async ? "async " : "") + "function" + (node.generator ? "*" : "") +
      input.slice(node.key.end, node.end)
    : input.slice(node.start, node.end);
  const script = new vm.Script(
    "const probe = (" + setup + ")(" + args +
    ");probe.call((function(){with(probe.scope){return (" + body + ")}})())",
  );
  const baseline = run(script);
  const reads = new Set(baseline.reads);
  const writes = new Map(baseline.writes.map((key) => [key, new Set()]));
  // Change exactly one observed input at a time; a correlated effect is
  // evidence about this simulation only, not a complete logical predicate.
  if (candidate.writes) {
    const variants = new Set([1, true, false, "0", "1", "on", "off", ...cases]);
    for (const field of baseline.reads.slice(0, 6)) {
      for (const value of [...variants].slice(0, 16)) {
        if (results.runs >= 900) break;
        const trial = run(script, field, value);
        for (const key of trial.reads) reads.add(key);
        for (const key of trial.writes) {
          if (!writes.has(key)) writes.set(key, new Set());
          if (!baseline.failed && !baseline.writes.includes(key)) writes.get(key).add(field);
        }
        for (const key of baseline.writes) {
          if (!trial.failed && !trial.writes.includes(key)) writes.get(key).add(field);
        }
      }
    }
  }
  const commands = Object.fromEntries([...writes].map(([key, fields]) => [key, [...fields]]));
  results.handlers.push([module, offset, [...reads], commands]);
}

walk(root, null);
results.format = format;
const chosen = candidates.filter(({ node, module, reads, writes }) =>
  (options.module === null || module === options.module) &&
  (options.offset === null ? reads || writes : Buffer.byteLength(input.slice(0, node.start)) === options.offset)
);
chosen.sort((a, b) => Number(b.writes) - Number(a.writes) || a.node.start - b.node.start);
results.candidates = chosen.length;
for (const candidate of chosen.slice(0, options.limit)) inspect(candidate);
process.stdout.write(JSON.stringify(results));
