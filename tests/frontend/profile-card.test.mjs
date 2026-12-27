import assert from "node:assert/strict";
import test from "node:test";
import { bindProfile, requestFor, profileSections } from "../../custom_components/holabrain/www/components/profile-layout.js";

const scope = {type:"0xE1", model:"TEST0001", subtype:"3", protocol:1};
const profile = {schema:1, device:scope, fields:{phase:"sensor", boost:"switch", level:"number"}};

test("presentation can only group visible rows, never bind a new action",()=>{
  const {states,device}=setup();
  const layout={
    groups:[
      {keys:["level","fake_power","phase"],titles:{ru:"Мойка"}},
      {keys:["level","boost","hidden"],titles:{ru:"Сушка"}},
    ],
    labels:{level:{ru:"Степень"},phase:{ru:"Этап"}},
  };
  const plan=bindProfile({...profile,layout},[device],states);
  const controls=profileSections(plan.controls,layout,"ru-RU");
  assert.deepEqual(controls.map(g=>g.title),["Мойка","Сушка"]);
  assert.deepEqual(controls.flatMap(g=>g.rows.map(r=>r.id)),["number.level","switch.extra"]);
  assert.equal(controls[0].rows[0].caption,"Степень");
  const readings=profileSections(plan.readings,layout,"en");
  assert.equal(readings.length,1);
  assert.equal(readings[0].rows[0].caption,"");
  assert(!requestFor(plan,"switch.fake_power","on"));
  assert(!requestFor(plan,"sensor.another",1));
  assert.deepEqual(profileSections(plan.controls,{groups:[null,{keys:"boost"}]},"en")
    .flatMap(g=>g.rows.map(r=>r.id)),["switch.extra","number.level"]);
});
const role = (role,state,attrs={})=>({state,attributes:{holabrain_role:role,...attrs}});
const field = (key,state,attrs={})=>({state,attributes:{holabrain_profile:scope,holabrain_field:key,...attrs}});
function setup(status="standby") {
  const states={
    "sensor.report": role("command_status","idle",{holabrain_profile:scope,holabrain_state:status}),
    "switch.renamed":role("power","on"),
    "switch.run":role("running",status==="running"?"on":"off"),
    "button.start":role("start_cycle","unknown"),
    "select.pick":role("program_select","eco",{options:["eco","auto"]}),
    "switch.extra":field("boost","on"), "sensor.another":field("phase","1"),
    "number.level":field("level","1",{min:1,max:4,step:1}),
    "switch.fake_power":{state:"on",attributes:{}},
    "switch.wrong":field("phase","off"), "switch.foreign":field("not_in_config","on"),
    "switch.hidden":role("child_lock","on"),
  };
  const entityIds=Object.keys(states);
  const device={id:"one",name:"Test",model:scope.model,entityIds,
    visibleEntityIds:entityIds.filter(id=>!["sensor.report","switch.hidden"].includes(id))};
  return {states,device,bind:()=>bindProfile(profile,[device],states)};
}

test("bind only the exact device and never fall back to another appliance",()=>{
  const {states,device}=setup();
  const second={...device,id:"two"};
  assert.equal(bindProfile(profile,[device,second],states).error,"ambiguous");
  assert.equal(bindProfile(profile,[device,{...second,entityIds:["sensor.offline"]}],states).error,"ambiguous");
  assert.equal(bindProfile(profile,[device,second],states,"two").device.id,"two");
  assert.equal(bindProfile(profile,[device],states,"two").error,"missing");
  for (const patch of [{type:"0xAC"},{protocol:2},{subtype:null},{model:"TEST0002"}]){
    const p={...profile,device:{...scope,...patch}};
    assert(!bindProfile(p,[device],states).device);
  }
  assert(!bindProfile(profile,[{...device,accountOnly:true}],states).device);
});

test("generated fields require a matching platform and cannot shadow built-in roles",()=>{
  const {states,bind}=setup();
  const plan=bind();
  assert.equal(plan.power.id,"switch.renamed");
  assert.deepEqual(plan.controls.map(r=>r.id).sort(),["number.level","switch.extra"]);
  assert.deepEqual(plan.readings.map(r=>r.id),["sensor.another"]);
  assert.equal(requestFor(plan,"switch.fake_power"),null);
  assert.equal(requestFor(plan,"switch.hidden"),null);
  states["switch.extra"].attributes.holabrain_profile={...scope,subtype:"1"};
  assert(!bind().device);
});

test("follow actual cycle phase, validate program and respect live blocks",()=>{
  const {states,bind}=setup();
  assert.equal(bind().action.caption,"start");
  assert.deepEqual(requestFor(bind(),"button.start"),["button","press",{entity_id:"button.start"}]);
  assert.equal(requestFor(bind(),"switch.run"),null);
  assert.equal(requestFor(bind(),"select.pick","fabricated"),null);
  assert.equal(requestFor(bind(),"select.pick","auto")[2].option,"auto");
  states["button.start"].attributes.holabrain_blocked="door_open";
  assert.equal(requestFor(bind(),"button.start"),null);
  const busy=setup("running");
  assert.equal(busy.bind().action.caption,"pause");
  assert.equal(requestFor(busy.bind(),"switch.run")[1],"turn_off");
  assert.equal(requestFor(busy.bind(),"button.start"),null);
  assert.equal(requestFor(busy.bind(),"select.pick","auto"),null);
  assert.equal(setup("pause").bind().action.caption,"resume");
  assert(!setup("fault").bind().action);
});

test("missing status, unknown values and invalid numbers cannot issue service calls",()=>{
  const {states,bind}=setup();
  assert.equal(requestFor(bind(),"number.level",2)[2].value,2);
  for (const value of ["",0,2.1,10,NaN]) assert.equal(requestFor(bind(),"number.level",value),null);
  states["switch.extra"].state="unknown";
  assert.equal(requestFor(bind(),"switch.extra"),null);
  for(const s of Object.values(states))s.state="unavailable";
  assert.equal(requestFor(bind(),"switch.renamed"),null);
});

test("an HTTP receipt leaves controls locked until command tracking settles",()=>{
  const {states,bind}=setup();
  states["sensor.report"].state="accepted";
  assert.equal(requestFor(bind(),"switch.renamed"),null);
  states["sensor.report"].state="confirmed";
  assert.equal(requestFor(bind(),"switch.renamed")[1],"turn_off");
});

test("washer, oven and native platforms use only the actions they expose",()=>{
  const {states,device}=setup("cooking");
  const add=(id,state)=>{
    states[id]=state;device.entityIds.push(id);device.visibleEntityIds.push(id);
  };
  delete states["switch.run"];
  delete states["button.start"];
  states["sensor.report"].attributes.holabrain_state="standby";
  add("switch.washer",role("running","off"));
  const plan=()=>bindProfile(profile,[device],states);
  assert.equal(requestFor(plan(),"switch.washer")[1],"turn_on");
  delete states["switch.washer"];
  add("button.pause",role("pause","unknown"));
  add("button.stop",role("stop","unknown"));
  assert.equal(requestFor(plan(),"button.stop"),null);
  states["sensor.report"].attributes.holabrain_state="cooking";
  assert.equal(requestFor(plan(),"button.pause")[1],"press");
  assert.equal(requestFor(plan(),"button.stop")[1],"press");
  add("climate.test",{state:"heat",attributes:{}});
  assert.equal(plan().native.id,"climate.test");
  assert.equal(requestFor(plan(),"climate.test"),null);
});
