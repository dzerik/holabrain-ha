import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { catalogue } from "../../scripts/plugin_fsm/weex/index.mjs";

function screens(t, files) {
  const root = mkdtempSync(join(tmpdir(), "screens-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return catalogue(
    Object.entries(files).map(([file, source]) => {
      const path = join(root, file);
      writeFileSync(path, source);
      return { file, path };
    }),
  );
}

test("duplicate screens keep both original byte locations and never run JS", (t) => {
  const call = "this.luaControl({params: {power: 1, title: this.label}})";
  const screen = 'throw Error("do not run");\n/* Мойка */ ' + call;
  const { commands, files } = screens(t, {
    "weex.js": "// no commands",
    "settings.js": screen,
    "copy.js": screen,
  });
  assert.equal(files.length, 3);
  assert.equal(commands.length, 1);
  const [cmd] = commands;
  assert.equal(cmd.action, "luaControl");
  assert.deepEqual(
    cmd.fields.map((f) => [f.key, f.value]),
    [
      ["power", 1],
      ["title", null],
    ],
  );
  assert.equal(cmd.sites.length, 2);
  assert.equal(cmd.sites[0].line, 2);
  assert.equal(cmd.sites[0].column, Buffer.byteLength("/* Мойка */ ") + 1);
  for (const { start, end } of cmd.sites) {
    assert.equal(Buffer.from(screen).subarray(start, end).toString(), call);
  }
});

test("follows webpack imports, assignments and dictionary switches with their evidence", (t) => {
  const bundle = `!function(modules){
    var cache={};
    function load(i){ if(cache[i])return cache[i].exports;
      var m=cache[i]={i:i,l:false,exports:{}};
      modules[i].call(m.exports,m,m.exports,load);m.l=true;return m.exports;
    }
    load.m=modules;load.c=cache;load.p="";return load(load.s=0);
  }([
    function(m,e,r) {
      var schema=r(1);
      function put(o,k,v){return k in o ? Object.defineProperty(o,k,{value:v}) : o[k]=v,o;}
      function click() {
        var cmd;
        return cmd=put({control_type:schema.control_type.value.eco},schema.timer.key,10),
          this.luaControl({params:cmd});
      }
    },
    function(m,e,r) {
      var a=r(2), b=r(3);
      m.exports=Object.assign({},this.fast?b:a,{timer:{key:"clock"}});
    },
    function(m) {m.exports={control_type:{value:{eco:5}}}},
    function(m) {m.exports={control_type:{value:{eco:"0x20"}}}}
  ]);`;
  const report = screens(t, { "weex.js": bundle });
  assert.equal(report.files[0].format, "webpack4");
  const [cmd] = report.commands;
  assert.equal(cmd.sites[0].module, "entry");
  assert.deepEqual(
    cmd.fields.filter((f) => f.key === "control_type").map((f) => [f.value, f.condition, f.module]),
    [
      ["0x20", "this.fast", 3],
      [5, "!this.fast", 2],
    ],
  );
  assert.ok(cmd.fields.some((f) => f.key === "clock" && f.value === 10));
});

test("follows Babel property sequences and preserves the predicates on merged options", (t) => {
  const report = screens(t, {
    "weex.js": `
    function set(o,k,v){return k in o ? Object.defineProperty(o,k,{value:v}):o[k]=v,o}
    var table, schema=(set(table={base:{key:"mode"}}, "timer", {key:"minutes"}), table);
    let params;
    this.luaControl({params:(params={mode:3},set(params,schema.timer.key,5),params)});
    this.luaQuery({params:Object.assign({},this.mode === 1 && set({},schema.timer.key,15))});
  `,
  });
  const [send, query] = report.commands;
  assert.deepEqual(
    send.fields.map((f) => [f.key, f.value]),
    [
      ["mode", 3],
      ["minutes", 5],
    ],
  );
  assert.equal(query.fields[0].condition, "this.mode === 1");
  assert.equal(query.fields[0].key, "minutes");
});

test("keeps dynamic arguments distinct from known literal fields and ignores lookalikes", (t) => {
  const { commands } = screens(t, {
    "weex.js": `
    const example = "luaControl({params:{power:0}})";
    app[luaControl]({params:{unrelated:true}});
    app["luaControl"]({params:dynamic});
    let arg; if (flag) arg={wrong:true};
    app.luaControl({params:arg});
    app.luaControl({params:{power:1, power:0}});
    app.luaQuery({params:{[key]:3, fixed:false, setpoint:this.value}});
  `,
  });
  assert.equal(commands.length, 4);
  assert.deepEqual(commands[0].fields, []);
  assert.deepEqual(commands[1].fields, []);
  assert.deepEqual(
    commands[2].fields.map((f) => f.value),
    [0],
  );
  assert.ok(commands[3].unknown.includes("key"));
  assert.deepEqual(
    commands[3].fields.map((f) => f.value),
    [false, null],
  );
});

test("exposes invalid screens instead of reporting an empty success", (t) => {
  const r = screens(t, {
    "page.js": "this.luaControl({params:",
    "other.js": "this.luaQuery({params:{}})",
  });
  assert.equal(r.files[0].format, "parse-error");
  assert.equal(r.commands.length, 1);
});

test("keeps an unresolved value separate from the module that defines a key", (t) => {
  const { commands } = screens(t, {
    "screen.js": `
    const names = {power:{key:'on'}};
    this.luaControl({params:{[names.power.key]:getPower(),level:active===true?1:0}});
  `,
  });
  assert.equal(commands[0].fields[0].value, null);
  assert.equal(commands[0].fields[0].module, undefined);
  assert.equal(commands[0].fields[2].condition, "!(active === true)");
});
