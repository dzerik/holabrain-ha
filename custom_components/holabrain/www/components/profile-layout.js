/** Plan the card from registry-scoped, live HA entities. Never consume a cloud instruction. */
const NATIVE = new Set(["light", "climate", "water_heater"]);
const WRITABLE = new Set(["switch", "button", "number", "select"]);
const DOMAINS = new Set(["sensor", "binary_sensor", "number", "switch", "select"]);
const unknown = value => value == null || ["unknown", "unavailable", ""].includes(value);

export function validProfile(profile) {
  const d = profile?.device;
  return profile?.schema === 1 && typeof d?.type === "string" && /^0x[A-F0-9]{2}$/.test(d.type)
    && typeof d.model === "string" && /^[A-Za-z0-9]{8}$/.test(d.model)
    && (d.subtype === null || (typeof d.subtype === "string" && /^[\w-]{1,24}$/.test(d.subtype)))
    && (d.protocol === null || (Number.isSafeInteger(d.protocol) && d.protocol >= 0))
    && !!profile.fields && typeof profile.fields === "object" && !Array.isArray(profile.fields)
    && Object.entries(profile.fields).every(([key, domain]) =>
      /^[A-Za-z][A-Za-z0-9_]{0,79}$/.test(key) && DOMAINS.has(domain)
      && (d.protocol !== null || !WRITABLE.has(domain)));
}

function matches(target, actual) {
  return actual && target.type === actual.type && target.model === actual.model &&
    target.subtype === actual.subtype && (target.protocol === null || target.protocol === actual.protocol);
}

export function profileTargets(profile, devices, states) {
  if (!validProfile(profile)) return [];
  return devices.filter(d => {
    if (d.accountOnly || d.model !== profile.device.model) return false;
    const markers = d.entityIds.map(id => states[id]?.attributes?.holabrain_profile).filter(Boolean);
    return markers.length && markers.every(m => matches(profile.device, m));
  });
}

function collect(profile, device, states) {
  const rows = [];
  for (const id of device.visibleEntityIds) {
    const obj = states[id];
    if (!obj) continue;
    const domain = id.split(".")[0];
    const attrs = obj.attributes || {};
    const field = attrs.holabrain_field;
    const role = field ? null : attrs.holabrain_role;
    if (field) {
      if (!matches(profile.device, attrs.holabrain_profile) ||
          !Object.hasOwn(profile.fields, field) || profile.fields[field] !== domain) continue;
    } else if (!role && !NATIVE.has(domain)) continue;
    if (["command_status","observed_cycles","maintenance"].includes(role)) continue;
    const value = obj.state;
    const options = Array.isArray(attrs.options) ? attrs.options.filter(x=>typeof x==="string") : [];
    const disabled = value === "unavailable" || !!attrs.holabrain_blocked ||
      (domain === "switch" && !["on","off"].includes(value)) ||
      (domain === "select" && !options.length) ||
      (domain === "number" && (unknown(value) || !Number.isFinite(Number(value))));
    rows.push({id, domain, role, field, value, options, attrs, disabled});
  }
  return rows;
}

/** Missing or ambiguous evidence deliberately produces no action targets. */
export function bindProfile(profile, devices, states, selected = "") {
  const targets = profileTargets(profile, devices, states);
  const candidates = selected ? targets.filter(d => d.id === selected) : targets;
  // An offline twin may lose its attributes. Never hand its card to the other unit.
  if (!selected && candidates.length === 1 && devices.some(d => !d.accountOnly &&
      d.id !== candidates[0].id && d.model === profile.device.model &&
      !d.entityIds.some(id => states[id]?.attributes?.holabrain_profile))) {
    return {error:"ambiguous"};
  }
  if (candidates.length !== 1) {
    const offline = devices.some(d => (!selected || d.id === selected) && !d.accountOnly &&
      d.model === profile?.device?.model && d.entityIds.every(id => !states[id] || states[id].state === "unavailable"));
    return {error:candidates.length ? "ambiguous" : offline ? "offline" : "missing"};
  }
  const device = candidates[0];
  const feedback = device.entityIds.map(id => states[id]).find(s =>
    s?.attributes?.holabrain_role === "command_status" && matches(profile.device, s.attributes.holabrain_profile));
  const rows = collect(profile, device, states);
  const find = (domain, ...roles) => rows.find(r => r.domain === domain && roles.includes(r.role));
  const native = rows.find(r => NATIVE.has(r.domain));
  const power = find("switch", "power");
  const live = rows.some(r => !unknown(r.value) && r.domain !== "button" &&
    !/^(energy|water)_(month|year)$/.test(r.role));
  const status = !live ? "offline" : feedback?.attributes.holabrain_state ||
    (power?.value === "off" ? "power_off" : "online");
  const active = ["running","pause","cooking"].includes(status);
  const waiting = ["standby","finished","cook_complete"].includes(status);
  const program = find("select","program_select","program","cook_mode");
  const running = find("switch","running");
  const start = find("button","start_cycle","start");
  const current = find("sensor","program");
  const stage = find("sensor","wash_stage","washing_phase");
  const time = find("sensor","remaining_time");
  const door = find("binary_sensor","door");
  const pauseButton = find("button","pause");
  const resumeButton = find("button","resume");
  const stop = find("button","stop");
  const wake = find("button","standby");
  let action = null;
  if (active && running) {
    const pause = status === "running";
    action = {...running, caption:pause?"pause":"resume",
      disabled:running.disabled || running.value !== (pause?"on":"off")};
  } else if (active && (status === "pause" ? resumeButton : pauseButton)) {
    action = status === "pause" ? {...resumeButton,caption:"resume"} : {...pauseButton,caption:"pause"};
  } else if (waiting && (start || running)) {
    const target = start || running;
    action = {...target, caption:"start", disabled:target.disabled ||
      (!start && running.value !== "off") || (program && !program.options.includes(program.value))};
  }
  if (action && ((door?.value === "on" && action.caption !== "pause") || power?.value === "off")) {
    action.disabled = true;
  }
  if (program && !waiting) program.disabled = true;
  const alerts = rows.filter(r => (r.domain === "binary_sensor" && r.value === "on" &&
    (r.attrs.device_class === "problem" || r.role === "door")) ||
    (["fault","oven_fault"].includes(r.role) && !unknown(r.value) && !["none","off","0"].includes(r.value)));
  const used = new Set([power,running,start,program,native,current,stage,time,...alerts,pauseButton,resumeButton]);
  if (!active && status !== "delay") used.add(stop);
  if (status !== "off") used.add(wake);
  const rest = rows.filter(r => !used.has(r));
  const controls = rest.filter(r => WRITABLE.has(r.domain));
  if (active || status === "delay") {
    for (const row of controls) {
      if (["wash_zone","extra_option","dry_level","wash_temperature","spin_speed"].includes(row.role)) {
        row.disabled = true;
      }
    }
  }
  const readings = rest.filter(r => !WRITABLE.has(r.domain));
  return {device, status, active, feedback, power, action, program, native, alerts, controls, readings,
    current:active ? current : null, stage:active ? stage : null, time:active ? time : null};
}

/** Apply optional display hints to *already bound* rows, never to service targets. */
export function profileSections(rows, layout, language) {
  const sections = [];
  const pending = new Set(rows);
  const fields = new Map(rows.filter(r=>r.field).map(r=>[r.field,r]));
  const text = labels => {
    const value = labels?.[language] ?? labels?.[language?.split("-")[0]];
    return typeof value === "string" && value.length <= 96 ? value.trim() : "";
  };
  for (const group of Array.isArray(layout?.groups) ? layout.groups : []) {
    if (!Array.isArray(group?.keys)) continue;
    const members = [];
    for (const key of group.keys) {
      const row = fields.get(key);
      if (!row || !pending.delete(row)) continue;
      members.push({...row, caption:text(layout.labels?.[key])});
    }
    if (members.length) sections.push({title:text(group.titles),rows:members});
  }
  if (pending.size) sections.push({title:"",rows:[...pending]});
  return sections;
}

/** A service and its target come only from the latest visible, enabled HA row. */
export function requestFor(plan, id, value) {
  if (!plan.device || plan.status === "offline" || ["sending","accepted"].includes(plan.feedback?.state)) return null;
  const row = [plan.power,plan.action,plan.program,...plan.controls].find(r=>r?.id===id);
  if (!row || row.disabled) return null;
  const data = {entity_id:id};
  switch (row.domain) {
    case "button": return ["button","press",data];
    case "switch": return ["switch",row.value === "on" ? "turn_off":"turn_on",data];
    case "select": return row.options.includes(value) && row.value !== value
      ? ["select","select_option",{...data,option:value}] : null;
    case "number": {
      const {min,max,step} = row.attrs;
      if (typeof value !== "number" || ![value,min,max,step].every(Number.isFinite) ||
          step <= 0 || value < min || value > max) return null;
      const n = (value-min)/step;
      return Math.abs(n-Math.round(n)) < 1e-7 ? ["number","set_value",{...data,value}] : null;
    }
    default: return null;
  }
}
