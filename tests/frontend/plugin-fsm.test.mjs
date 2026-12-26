import assert from "node:assert/strict";
import test from "node:test";
import { blocked, explore, trace } from "../../scripts/plugin_fsm/simulator.mjs";

const edge = (source, target, overrides) => ({
  source, target, guard:"", kind:"local", checks:[], ...overrides
});


test("ordered status predicates compare a snapshot without evaluating source text", async () => {
  const { classify } = await import("../../scripts/plugin_fsm/simulator.mjs");
  const field = ["field","state"];
  const rules = [
    {kind:"priority", target:"bad", predicate:["in", ["field","error"], ["1","2"]]},
    {kind:"priority", target:"work", predicate:["==", ["num",field], ["constant",1]]},
    {kind:"priority", target:"rest", predicate:["default"]},
  ];
  assert.equal(classify(rules,{error:"0",state:"1"}).state,"work");
  assert.equal(classify(rules,{error:"2",state:"1"}).state,"bad");
  assert.equal(classify(rules,{error:"0",state:"0"}).state,"rest");
  assert.equal(classify(rules,{state:"1"}).missing,"error");
  assert.equal(classify([{...rules[0],predicate:["unexpected"]}],{}).state,undefined);
});
const door = {field:"doorstatus", op:"!==", value:"0", bypass:false};
const spin = edge("wash","spin",{guard:"!loading", checks:[door]});
const cycle = [spin,edge("spin","dry"),edge("spin","wash"),edge("wash",null)];
const ready = {doorstatus:"1",loading:false};

test("a missing observation or unknown condition keeps the edge disabled", () => {
  assert.deepEqual(blocked(spin, ready), []);
  assert.deepEqual(blocked(spin, {loading:false}), ["doorstatus"]);
  assert.deepEqual(blocked(spin, {...ready, doorstatus:"0"}), ["doorstatus"]);
  assert.deepEqual(blocked(spin, {...ready, loading:true}), ["loading"]);
  assert.deepEqual(blocked({...spin, checks:[{...door,bypass:true}]},{loading:false}), []);
  assert.ok(blocked({...spin,guard:"unknown()"},ready).length);
});

test("phase and source restrictions are respected", () => {
  const edge = {...spin,guard:"!(phase === LIST.DRY) && !loading",
    checks:[{field:"machineStatus",op:"!==",value:"STOP",bypass:false}]};
  assert.deepEqual(blocked(edge,{...ready,phase:"DRY"}),["phase"]);
  assert.deepEqual(blocked(edge,{...ready,phase:"WASH"}),[]);
  assert.deepEqual(blocked({...edge,source:"js1.LIST.STOP"},{...ready,phase:"WASH"}),["machineStatus"]);
});

test("bounded reachability never invents missing edges, including through cycles", () => {
  const paths=explore(cycle,"wash",ready);
  assert.deepEqual(paths.get("dry"),[spin,cycle[1]]);
  assert.equal(paths.get("wash").length,0);
  assert.equal(paths.size,3);
  assert.equal(explore(cycle,"wash",{...ready,doorstatus:"0"}).size,1);
});

test("replay preserves writes on both sides of a command", () => {
  const t = {...spin,order:["write","send","write"],command:{power:"1"},
             writes:[{state:"standby"},{state:"spin"}]};
  assert.deepEqual(trace(t),["standby","power=1","spin"]);
});
