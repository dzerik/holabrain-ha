// Run an offline scenario against a saved profile, using the browser's interpreter.
import {readFileSync} from "node:fs";
import {pathToFileURL} from "node:url";
import {calculate, classifySnapshot, preview} from "./offline.mjs";

function snapshot(data = {}) {
  if (!data || typeof data !== "object" || Array.isArray(data) ||
      Object.values(data).some(v => !["number","string","boolean"].includes(typeof v)))
    throw Error("Expected an object containing scalar fields");
  return data;
}

export function replay(profile, scenario) {
  if (profile.schema !== 1 || !Array.isArray(profile.recipes) || !Array.isArray(scenario.steps))
    throw Error("Expected a compiled profile with recipes and a list of steps");
  const machine = profile.behavior;
  let facts = snapshot(scenario.facts);
  let current = scenario.state ?? classifySnapshot(machine,facts).state;
  if (current && !Object.hasOwn(machine.states,current)) throw Error("Unknown starting state");
  const result = {initial:current ?? null, steps:[]};
  for (const step of scenario.steps) {
    const recipe = profile.recipes.find(r => r.id === step.id);
    if (!recipe) throw Error("Unknown template");
    facts = {...facts,...snapshot(step.facts)};
    const row = preview(machine,recipe,current,facts,snapshot(step.parameters));
    result.steps.push({id:recipe.id,...row});
    if (row.issues.length) break;
    if (row.next) current = row.next;
  }
  result.final = current ?? null;
  result.computed = Object.fromEntries(profile.formulas.map(f=>[f.name,calculate(f.expression,facts)]));
  return result;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    if (process.argv.length !== 4) throw Error("Usage: node replay.mjs profile.json scenario.json");
    const [profile, scenario] = process.argv.slice(2).map(p=> JSON.parse(readFileSync(p,"utf8")));
    const result = replay(profile,scenario);
    console.log(JSON.stringify(result,null,2));
    if (result.steps.some(s=>s.issues.length)) process.exitCode = 1;
  } catch (error) {
    console.error(error instanceof SyntaxError ? "Invalid JSON" : error.message);
    process.exitCode = 2;
  }
}
