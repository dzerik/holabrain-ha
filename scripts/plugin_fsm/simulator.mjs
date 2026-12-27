// No plugin code is executed here. The interpreter accepts a small set of checks.
export function constraints(edge) {
  const conditions = (edge.checks || []).filter(c => c.bypass !== true);
  for (const raw of (edge.guard || "").split(" && ").filter(Boolean)) {
    if (raw === "!loading") {
      conditions.push({field:"loading", op:"is", value:false});
      continue;
    }
    const excluded = /^!\((\w+) === \w+\.(\w+)\)$/.exec(raw);
    if (excluded) conditions.push({field:excluded[1], op:"!==", value:excluded[2]});
    else conditions.push({field:raw, op:"unknown"});
  }
  return conditions;
}


// Evaluate data-only expressions from the reducer. Never run source text or callbacks.
function read(node, snapshot) {
  const [op,a,b] = node || [];
  if (op === "default") return true;
  if (op === "constant") return a;
  if (op === "field") {
    if (!Object.hasOwn(snapshot,a) || snapshot[a] == null || snapshot[a] === "") throw Error(a);
    return snapshot[a];
  }
  if (!["num","in","==","===","&&","||",">"].includes(op)) throw Error("?");
  const left = read(a,snapshot);
  if (op === "num") {
    if (!Number.isFinite(+left)) throw Error(a[1] || "?");
    return +left;
  }
  if (op === "in") return b.includes(String(left));
  if (op === "&&") return left && read(b,snapshot);
  if (op === "||") return left || read(b,snapshot);
  const right = read(b,snapshot);
  if (op === "==") return left == right;
  if (op === "===") return left === right;
  return left > right;
}

export function classify(rules,snapshot) {
  let state;
  try {
    for (const rule of rules) {
      if (rule.kind === "override" && !state) continue;
      if (rule.kind !== "override" && state) break;
      if (read(rule.predicate,snapshot)) state=rule.target;
    }
  } catch (error) {
    return {missing:error.message};
  }
  return {state};
}

export function blocked(edge, facts) {
  const missing = [];
  for (const c of constraints(edge)) {
    const actual = c.field === "machineStatus" ? edge.source?.split(".").at(-1)
      : Object.hasOwn(facts,c.field) ? facts[c.field] : undefined;
    if (actual == null || c.bypass === null ||
        !(c.op === "is" ? actual === c.value : c.op === "!==" && actual !== c.value)) {
      missing.push(c.field);
    }
  }
  return missing;
}

/** Shortest local paths for a fixed set of inputs. An intermediate write is not a new event. */
export function explore(edges, start, facts) {
  const paths = new Map([[start,[]]]);
  for (const [source, path] of paths) {
    for (const edge of edges) {
      if (edge.source !== source || !edge.target || edge.kind !== "local" ||
          paths.has(edge.target) || blocked(edge, facts).length) continue;
      paths.set(edge.target, [...path, edge]);
    }
  }
  return paths;
}

export function trace(edge) {
  const command = Object.entries(edge.command || {}).map(([k,v])=>k+"="+v).join(" ");
  let index = 0;
  if (!edge.order) return [command, edge.target].filter(Boolean);
  return edge.order.map(op => op === "send" ? command : edge.writes[index++].state);
}
