import test from "node:test";
import assert from "node:assert/strict";
import {calculate, classifySnapshot, exampleSnapshot, preview} from "../../scripts/device_profiles/offline.mjs";
import {replay} from "../../scripts/device_profiles/replay.mjs";

const edge = {source:"demo.READY",target:"demo.BUSY",kind:"local",guard:"!loading",
  checks:[{field:"lid",op:"!==",value:"0",bypass:false}],
  order:["write","send","write"],writes:[{state:"demo.QUEUE"},{state:"demo.BUSY"}]};
const machine = {states:{"demo.READY":{},"demo.BUSY":{}}, transitions:[edge],
  rules:[{kind:"priority",predicate:["==",["num",["field","power"]],["constant",1]],target:edge.source},
    {kind:"priority",predicate:["default"],target:edge.target}]};
const recipe = {id:"edge-0",edge:0,fields:["power","zone"],fixed:{power:"3"},parameters:["zone"],unresolved:[]};
const facts = {power:"1",loading:false,lid:"1"};
const formula = ["+",["*",["constant",256],["field","hi"]],["field","lo"]];
const profile = {schema:1,behavior:machine,recipes:[recipe],formulas:[{name:"time",expression:formula}]};

test("a compound action has immutable constants, ordered writes and no device echo",()=>{
  const output = preview(machine,recipe,edge.source,facts,{zone:"2",power:"0",extra:"1"});
  assert.deepEqual(output.issues,[]);
  assert.equal(output.next,edge.target);
  assert.deepEqual(output.command,{power:"3",zone:"2"});
  assert.deepEqual(output.steps,[{state:"demo.QUEUE"},{command:output.command},{state:"demo.BUSY"}]);
  assert.equal(facts.power,"1");
});

test("unknown, blocked and mistyped guards cannot create a transition",()=>{
  for (const patch of [{lid:"0"},{lid:0},{loading:true},{loading:undefined}]){
    const row = preview(machine,recipe,edge.source,{...facts,...patch},{zone:"2"});
    assert.equal(row.next,null);
    assert.ok(row.issues.length);
  }
  assert.equal(preview(machine,recipe,edge.source,facts).next,null);
  assert.equal(preview(machine,recipe,edge.target,facts,{zone:"2"}).next,null);
  const partial={...recipe,unresolved:["conditional binding"]};
  assert.equal(preview(machine,partial,edge.source,facts,{zone:"2"}).next,null);
  const broken={...machine,transitions:[{...edge,guard:"unknown()"}]};
  assert.equal(preview(broken,recipe,edge.source,facts,{zone:"2"}).next,null);
});

test("a command without a graph never changes state",()=>{
  const group={fields:["x"],fixed:{},parameters:["x"],when:{ready:"1"},unresolved:[]};
  const input={x:"123"};
  assert.ok(preview(machine,group,null,{},input).issues.length);
  const row=preview(machine,group,null,{ready:1},input);
  assert.deepEqual(row.command,input);
  assert.equal(row.next,null);
  const traced = {...group,event:"trace",codes:["0","1"]};
  assert.ok(preview(machine,traced,null,{ready:1},input).issues.length);
  assert.deepEqual(preview(machine,traced,null,{ready:1},{x:"1"}).command,{x:"1"});
});

test("classify only when rules have the required fields and a single axis",()=>{
  assert.equal(classifySnapshot(machine,{}).missing,"power");
  assert.equal(classifySnapshot(machine,facts).state,edge.source);
  assert.equal(classifySnapshot({rules:[]},facts).state,undefined);
  assert.equal(classifySnapshot({rules:[...machine.rules,{kind:"priority",target:"other.TEST"}]},facts).state,undefined);
  assert.deepEqual(exampleSnapshot(machine,edge.source,{}, {power:[0,1]}),{power:"1"});
  assert.equal(exampleSnapshot(machine,edge.source,{}, {power:[0,2]}),null);
});

test("computed fields have bounded arithmetic and require complete numeric input",()=>{
  assert.equal(calculate(formula,{hi:"1",lo:12}),268);
  assert.equal(calculate(formula,{hi:"1"}),null);
  for(const v of [true,"",null,"1+1","Infinity","0x10",2**54])
    assert.equal(calculate(formula,{hi:v,lo:1}),null);
  assert.equal(calculate(["/",["constant",12],["constant",0]],{}),null);
  assert.equal(calculate(["<<",["constant",1],["constant",31]],{}),-2147483648);
  assert.equal(calculate(["constructor",["constant",12],["constant",5]],{}),null);
  let deep=["constant",1];
  for(let i=0;i<17;i++)deep=["+",deep,["constant",1]];
  assert.equal(calculate(deep,{}),null);
});

test("offline replay stops at the first rejected step and preserves inputs",()=>{
  const step={id:"edge-0",parameters:{zone:"1"},facts:{lo:"2"}};
  const scenario={facts:{...facts,hi:2},steps:[step,step,step]};
  const result=replay(profile,scenario);
  assert.equal(result.initial,edge.source);
  assert.equal(result.final,edge.target);
  assert.equal(result.computed.time,514);
  assert.equal(result.steps.length,2);
  assert.ok(result.steps[1].issues.length);
  assert.throws(()=>replay(profile,{steps:[{id:"bad"}]}));
  assert.throws(()=>replay(profile,{steps:[],facts:{obj:{}}}));
  assert.throws(()=>replay(profile,{steps:[],state:"other"}));
});
