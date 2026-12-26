import assert from "node:assert/strict";
import test from "node:test";
import { dishwasherCycle } from "../../custom_components/holabrain/www/components/dishwasher-cycle.js";

const plan = ["pre_wash", "main_wash", "rinse", "drying"];
const resolve = (overrides = {}) => dishwasherCycle({
  available: true, power: "on", running: "on", stage: "main_wash",
  options: ["idle", ...plan, "finished"], plan, remaining: 185, unit: "min",
  draft: "rapid", ...overrides,
});

test("the machine determines live order, programme and remaining time", () => {
  const cycle = resolve();
  assert.equal(cycle.programRole, "program");
  assert.equal(cycle.status, "running");
  assert.equal(cycle.minutes, 185);
  assert.deepEqual(cycle.stages, plan);
  assert.equal(cycle.stages.indexOf(cycle.stage), 1);
  const extended = ["rinse", "custom", "main_wash"];
  assert.deepEqual(resolve({options: extended, plan: extended}).stages, extended);
});

test("no speculative sequence for incomplete or contradictory data", () => {
  for (const bad of [null, [], "main_wash", ["rinse"], ["main_wash", "main_wash"],
    ["main_wash", "unknown"], ["idle", "main_wash"], ["main_wash", "finished"]]) {
    const cycle = resolve({plan: bad});
    assert.equal(cycle.stage, "main_wash");
    assert.deepEqual(cycle.stages, []);
  }
  for (const stage of [null, "idle"]) {
    assert.equal(resolve({stage}).stage, null);
    assert.deepEqual(resolve({stage}).stages, []);
  }
});

test("power, faults, delay and completion take priority over residual wash readings", () => {
  for (const [status, patch] of [
    ["offline", {available: false, power: "off"}],
    ["off", {power: "off", fault: "leak"}],
    ["fault", {fault: "leak", delayActive: true}],
    ["delay", {delayActive: true, stage: "finished"}],
    ["finished", {stage: "finished"}],
    ["standby", {stage: "idle", running: null}],
  ]) {
    const cycle = resolve(patch);
    assert.equal(cycle.status, status);
    assert.equal(cycle.stage, null);
    assert.equal(cycle.minutes, null);
    assert.deepEqual(cycle.stages, []);
    if (["offline", "off"].includes(status)) assert.equal(cycle.programRole, null);
    if (status === "standby") assert.equal(cycle.programRole, "program_select");
  }
});

test("pause needs an explicit signal even if the stage is known", () => {
  const cycle = resolve({running: null});
  assert.equal(cycle.status, "uncertain");
  assert.equal(cycle.stage, "main_wash");
  assert.equal(cycle.minutes, null);
  assert.deepEqual(cycle.stages, []);
  assert.equal(resolve({running: "off", stage: null}).status, "paused");
  assert.equal(resolve({running: "off"}).minutes, 185);
});

test("duration follows the HA unit and rejects unusable countdowns", () => {
  for (const [remaining, unit, expected] of [
    [1.5, "h", 90], [7200, "s", 120], [0, "min", 0], [15, undefined, 15],
    [-1, "min", null], [NaN, "min", null], [null, "min", null], [42, "?", null],
  ]) assert.equal(resolve({remaining, unit}).minutes, expected);
});
