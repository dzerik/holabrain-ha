/** HTTP command builder. The HA action owns all schemas, validation and cloud I/O. */
import { html, nothing } from "../lit-base.js";

const pretty = value => JSON.stringify(value, null, 2);
const blank = () => ({action:"query", parameters:{}, confirmed:false, result:null});
const devices = panel => (panel._info?.devices || []).filter(d => d.device_id);

export function openRequests(panel, id) {
  if (panel._busy.request) return;
  const list = devices(panel);
  const target = id === undefined ? panel._device?.device_id || (list.length === 1 ? list[0].device_id : "") : id;
  const device = list.find(d => d.device_id === target);
  panel._draft = {...blank(), id:device?.device_id || "", schema:null};
  if (!device) return;
  return panel._perform("debug_request", {action:"schema", device_id:target}, "request", schema => {
    if (panel._draft?.id === target) panel._draft = {...panel._draft, schema};
  });
}

function valid(spec, value) {
  if (!spec) return false;
  if (spec.choices) return Object.values(spec.choices).includes(value);
  return /^(0|[1-9]\d*)$/.test(value) && Number(value) >= spec.min &&
    Number(value) <= spec.max && (Number(value)-spec.min) % spec.step === 0;
}

function control(panel, key, spec, parameters, required, edit) {
  const t = panel.t, value = parameters[key], included = value !== undefined;
  const fields = panel._draft.schema.fields, selected = Object.keys(parameters);
  const conflict = !included && selected.length > 0 &&
    (spec.alone || selected.some(k => fields[k]?.alone));
  const change = next => {
    const updated = {...parameters};
    if (next === undefined) delete updated[key];
    else updated[key] = next;
    edit({parameters:updated});
  };
  const id = "param-" + key;
  const label = name => {
    if (key === "runState" || key === "startPause") {
      if (name === "on") return t("resume");
      if (name === "off") return t("pause");
    }
    const translated = t("cmd_" + name);
    return translated === "cmd_" + name ? name : translated;
  };
  return html`<div class="parameter">
    <label class="check">
      ${required ? nothing : html`<input type="checkbox" id=${"include-"+key} .checked=${included}
        ?disabled=${conflict || panel._busy.request}
        @change=${e=>change(e.target.checked ? "" : undefined)}>`}
      <span>${label(key)}${label(key)===key ? nothing : html`<small>${key}</small>`}</span>
    </label>
    ${included || required ? spec.choices ? html`
      <select aria-label=${label(key)} id=${id} ?disabled=${panel._busy.request}
        @change=${e=>change(e.target.value)}>
        <option value="" ?selected=${!value}>${t("cmd_choose")}</option>
        ${Object.entries(spec.choices).map(([name,code])=>html`
          <option value=${code} ?selected=${value===code}>${label(name)} · ${code}</option>`)}
      </select>` : html`
      <input type="number" aria-label=${label(key)} id=${id} min=${spec.min} max=${spec.max}
        step=${spec.step} placeholder=${spec.min+" – "+spec.max} .value=${value ?? ""}
        aria-invalid=${String(!!value && !valid(spec,value))} ?disabled=${panel._busy.request}
        @input=${e=>change(e.target.value)}>` : nothing}
  </div>`;
}

export function requestBuilder(panel) {
  const t = panel.t, draft = panel._draft;
  if (!draft) return nothing;
  const {id, action, schema, parameters, confirmed, result} = draft;
  const device = devices(panel).find(d => d.device_id === id);
  const writing = action !== "query", start = action === "start";
  const fields = {...(start ? schema?.start : schema?.fields)};
  const extras = start && schema?.extras_by_program?.[parameters.modeEU];
  if (extras) fields.addFuncEU = {choices:extras};
  const keys = Object.keys(parameters);
  const complete = !writing || (keys.length && keys.every(k=>valid(fields[k], parameters[k])) &&
    (!start || keys.length === Object.keys(fields).length));
  const payload = writing ? {instruction:{...parameters,...(start ? schema.start_fixed : {})}} : {query:"1"};
  const busy = panel._busy.request;
  const enabled = device && schema && !busy && complete && (!writing || (confirmed && device.online));
  const edit = changes => {
    panel._error = "";
    const next = changes.parameters;
    const allowed = start && schema?.extras_by_program?.[next?.modeEU];
    if (allowed && next.addFuncEU && !Object.values(allowed).includes(next.addFuncEU)) {
      next.addFuncEU = allowed.none;
    }
    panel._draft = {...draft,confirmed:false,result:null,...changes};
  };
  const send = () => {
    if (!enabled || panel._draft !== draft || panel._busy.request) return;
    edit({});
    const data = {device_id:id, action, ...(writing ? {parameters,confirm:true} : {})};
    return panel._perform("debug_request", data, "request", response => {
      if (panel._draft?.id === id) panel._draft = {...panel._draft, result:response};
    });
  };
  const capture = panel._info?.capture?.active;
  const journal = () => {
    panel._view = "journal"; panel._deviceRef = device.device_ref; panel._snapshot = null;
    panel._direction = panel._level = panel._transport = panel._search = "";
    panel._openedModel = "";
  };
  return html`<section class="surface" aria-label=${t("cmd_title")}>
    <div class="request-grid">
      <div class="form">
        <label>${t("cmd_device")}<select id="request-device" ?disabled=${busy}
          @change=${e=>openRequests(panel,e.target.value)}>
          <option value="" ?selected=${!device}>${t("cmd_choose")}</option>
          ${devices(panel).map(d=>html`<option value=${d.device_id} ?selected=${id===d.device_id}>
            ${d.name} · ${d.model}</option>`)}
        </select></label>
        ${!device ? nothing : !schema ? busy ? t("debug_loading") :
          html`<button @click=${()=>openRequests(panel,id)}>${t("cmd_retry")}</button>` : html`
          <label>${t("cmd_action")}<select id="request-action" ?disabled=${busy}
            @change=${e=>edit({...blank(),action:e.target.value})}>
            <option value="query" ?selected=${!writing}>${t("cmd_query")}</option>
            ${Object.keys(schema.fields).length ? html`<option value="set" ?selected=${action==="set"}>${t("cmd_set")}</option>` : nothing}
            ${Object.keys(schema.start).length ? html`<option value="start" ?selected=${start}>${t("cmd_start")}</option>` : nothing}
          </select></label>
          ${writing ? html`<div>
            ${Object.entries(fields).map(([key,spec])=>control(panel,key,spec,parameters,start,edit))}
          </div>` : nothing}
          <p class="help">${t(writing ? start ? "cmd_start_help" : "cmd_set_help" : "cmd_help")}</p>
        `}
      </div>
      ${!device || !schema ? nothing : html`<div class="form">
        <div class="body-head"><h3>${t("cmd_preview")}</h3>
          ${complete ? panel._copy(payload) : nothing}</div>
        ${complete ? html`<pre id="request-json">${pretty(payload)}</pre>` :
          html`<p class="help" role="status">${t("cmd_missing")}</p>`}
        ${writing ? html`<label class="check">
          <input type="checkbox" id="request-confirm" ?disabled=${!complete || busy || !device.online}
            .checked=${confirmed} @change=${e=>edit({confirmed:e.target.checked})}>
          ${t(start ? "cmd_confirm_start" : "cmd_confirm")} · ${device.name}</label>` : nothing}
        ${writing && !device.online ? html`<div class="error">${t("cmd_offline")}</div>` : nothing}
        <button id="request-send" class="primary" ?disabled=${!enabled} @click=${send}>
          ${t(busy ? "sending" : writing ? "debug_send" : "cmd_query")}</button>
        ${result?.accepted ? html`<p role="status" id="request-accepted">${t("cmd_accepted")}</p>` : nothing}
      </div>`}
    </div>
    ${device && result?.response ? html`<div class="result">
      <div class="body-head"><h3>${t("debug_response")}</h3>${panel._copy(result.response)}</div>
      <pre id="request-response">${pretty(result.response)}</pre>${panel._values(result.response)}
    </div>` : nothing}
    ${device ? html`<div class="row request-footer">
      <button id="request-capture" ?disabled=${panel._busy.capture}
        @click=${()=>panel._capture(capture ? "stop" : "start")}>${t(capture ? "debug_stop" : "debug_start")}</button>
      <button id="request-journal" @click=${journal}>${t("debug_journal")}</button>
      <span id="request-hint" class="help">${t(capture ? "cmd_recording" : "cmd_trace")}</span>
    </div>` : nothing}
  </section>`;
}
