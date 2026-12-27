// Pure appliance simulator. Only the reducer and the local writes are simulated.
import {classify, constraints} from "../plugin_fsm/simulator.mjs";

const own = (obj, key) => Object.hasOwn(obj, key);
const scalar = v => typeof v === "boolean" || Number.isFinite(v) ||
  (typeof v === "string" && v.trim().length > 0 && v.length <= 128);
const finite = n => Number.isFinite(n) && Math.abs(n) <= Number.MAX_SAFE_INTEGER;
const operators = {
  "+":(a,b)=>a+b, "-":(a,b)=>a-b, "*":(a,b)=>a*b, "/":(a,b)=>a/b, "%":(a,b)=>a%b,
  "<<":(a,b)=>a<<b, ">>":(a,b)=>a>>b, "|":(a,b)=>a|b, "&":(a,b)=>a&b,
};

export function calculate(expression, facts) {
  let left = 63;
  function readNumber(node, depth) {
    if (--left < 0 || depth > 16 || !Array.isArray(node)) return null;
    const [op, a, b] = node;
    if (node.length === 2 && op === "constant") return finite(a) ? a : null;
    if (node.length === 2 && op === "field" && own(facts, a)) {
      let v = facts[a];
      if (typeof v === "string" && v.length <= 64 &&
          /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$/.test(v.trim())) v = Number(v);
      return finite(v) ? v : null;
    }
    if (node.length !== 3 || !own(operators, op)) return null;
    const x = readNumber(a, depth+1), y = readNumber(b, depth+1);
    if (x === null || y === null) return null;
    const value = operators[op](x, y);
    return finite(value) ? value : null;
  }
  return readNumber(expression, 1);
}

export function classifySnapshot(machine, facts) {
  const rules = machine.rules.filter(r => ["priority","override"].includes(r.kind));
  if (!rules.length) return {missing:"правила определения состояния"};
  // Do not guess priority across unrelated state axes.
  if (new Set(rules.map(r=>r.target.split(".").slice(0,-1).join("."))).size > 1)
    return {missing:"выбор группы состояний"};
  return classify(rules, facts);
}

// Choose synthetic inputs only when the reducer actually returns the requested phase.
export function exampleSnapshot(machine, current, base, domains) {
  const keys = Object.keys(domains);
  if (!keys.length || keys.length > 12) return null;
  const trial = {...base};
  let budget = 2048;
  function search(i) {
    if (--budget < 0) return null;
    if (i === keys.length) return classifySnapshot(machine,trial).state === current ? {...trial} : null;
    const key = keys[i];
    for (const v of new Set(["0", ...domains[key].slice(0,20).map(String)])) {
      trial[key]=v;
      const sample=search(i+1);
      if (sample) return sample;
      if (budget <= 0) break;
    }
    return null;
  }
  return search(0);
}

export function preview(machine, recipe, current, facts, inputs = {}) {
  const issues = [...recipe.unresolved];
  const edge = recipe.edge == null ? null : machine.transitions[recipe.edge];
  if (recipe.edge != null && !edge) issues.push("переход не найден");
  if (edge) {
    if (current !== edge.source) issues.push("нужно состояние " + edge.source);
    if (edge.kind !== "local" || !edge.target) issues.push("неизвестен результат перехода");
    for (const c of constraints(edge)) {
      const expected = c.value;
      const actual = c.field === "machineStatus" ? edge.source?.split(".").at(-1) :
        own(facts,c.field) ? facts[c.field] : undefined;
      if (c.bypass === null || !["is","!=="].includes(c.op)) issues.push("неизвестное условие " + c.field);
      else if (!scalar(actual) || typeof actual !== typeof expected ||
               (c.op === "is" ? actual !== expected : actual === expected))
        issues.push(c.field + (c.op === "is" ? " = " : " ≠ ") + JSON.stringify(expected));
    }
  }
  for (const [k,v] of Object.entries(recipe.when || {})) {
    if (!own(facts,k) || !scalar(facts[k]) || String(facts[k]) !== v) issues.push(k+" = "+v);
  }
  const command = {...recipe.fixed};
  for (const k of recipe.parameters) {
    const v = own(inputs,k) ? inputs[k] : undefined;
    if (!scalar(v) || v === "?") issues.push("заполните " + k);
    else if (recipe.event === "trace" && !recipe.codes?.includes(v)) issues.push("неизвестный код " + k);
    else command[k]=v;
  }
  if (!recipe.fields.length || !recipe.fields.every(k=>own(command,k))) issues.push("неполное тело");
  const steps = [];
  if (edge) {
    let n=0;
    for (const op of edge.order || []) {
      if (op === "send") steps.push({command});
      else if (op === "write" && edge.writes?.[n]?.state) steps.push({state:edge.writes[n++].state});
      else issues.push("неизвестный шаг");
    }
    if (!steps.some(s=>s.command) || steps.filter(s=>s.state).at(-1)?.state !== edge.target)
      issues.push("неполная последовательность");
  }
  // An isolated payload cannot alter a simulated state without a local transition.
  return {issues:[...new Set(issues)], command, steps, next:issues.length ? null : edge?.target ?? null};
}
