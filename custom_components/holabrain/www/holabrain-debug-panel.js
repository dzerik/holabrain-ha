/** Administrator console: all cloud access stays in Home Assistant actions. */
import { LitElement, html, css, nothing, define } from "./lit-base.js";
import { controls, surfaces } from "./styles.js";
import { translator } from "./i18n.js";
import "./components/holabrain-copy-button.js";
import { openRequests, requestBuilder } from "./components/request-builder.js";
import { applianceInspector } from "./components/appliance-inspector.js";
import "./holabrain-laboratory.js";

const json = value => JSON.stringify(value, null, 2);
const bytes = value => new TextEncoder().encode(value).length;

class HolabrainDebugPanel extends LitElement {
  static get properties() {
    const state = ["_draft", "_details", "_view", "_entries", "_entry", "_info", "_events", "_busy", "_error", "_pollError",
      "_deviceRef", "_search", "_transport", "_direction", "_level", "_paused", "_duration",
      "_topicChoice", "_customTopic", "_payload", "_format", "_qos", "_retain",
      "_catalog", "_catalogOpen", "_catalogFilter",
      "_profileRef", "_model", "_modelType", "_modelResult", "_publishResult", "_snapshot", "_expanded", "_openedModel"];
    return { hass: {type: Object}, ...Object.fromEntries(state.map(key => [key, {state: true}])) };
  }

  constructor() {
    super();
    Object.assign(this, {
      hass: null, _view: "entities", _entries: [], _entry: "", _info: null, _events: [], _busy: {},
      _error: "", _pollError: "", _deviceRef: null, _profileRef: null, _search: "", _transport: "", _direction: "",
      _level: "", _paused: false, _duration: 15, _topicChoice: "", _customTopic: "",
      _payload: "{}", _format: "json", _qos: 0, _retain: false, _model: "", _modelType: "0xE1",
      _modelResult: null, _publishResult: null, _snapshot: null, _expanded: {}, _openedModel: "",
      _catalog: null, _catalogOpen: false, _catalogFilter: "",
      _context: 0, _captureRevision: 0, _cursor: 0, _generation: null, _timer: null, _readContext: null,
      _lastRead: -Infinity, _running: false,
    });
    this._visibility = () => this._syncPolling();
  }

  static get styles() {
    return [surfaces, controls, css`
      :host { display:block; min-width:0; color:var(--primary-text-color,#212121); }
      * { box-sizing:border-box; }
      h2 { font-size:1.15rem; margin:0 0 12px; font-weight:500; }
      h3 { font-size:1rem; margin:0 0 10px; font-weight:500; }
      h4 { margin:8px 0; font-size:.9rem; font-weight:500; }
      p { line-height:1.5; margin:8px 0; }
      [hidden] { display:none !important; }
      .surface { padding:20px; min-width:0; }
      .account { display:grid; grid-template-columns:minmax(180px,.9fr) repeat(2,minmax(0,1fr));
        margin-bottom:18px; column-gap:20px; align-items:start; }
      .account label { color:var(--hb-muted); font-size:13px; }
      .account details { border:none; min-width:0; padding-left:20px;
        border-left:1px solid var(--divider-color,#ddd); }
      .account summary { padding:0; display:block; list-style:none; }
      .account summary::-webkit-details-marker { display:none; }
      .account summary strong { display:flex; align-items:center; gap:8px; font-size:14px; }
      .account summary strong::before { content:""; width:8px; height:8px; flex:none;
        border-radius:50%; background:currentColor; }
      .account summary strong::after { content:"+"; color:var(--hb-muted); margin-left:auto; }
      .account details[open] strong::after { content:"−"; }
      .account .meta { margin-top:5px; gap:4px 16px; font-size:13px; line-height:1.55; }
      .views { display:flex; flex-wrap:wrap; gap:4px; margin-bottom:20px; }
      .views button { border:0; padding:9px 16px; font-size:14px; color:var(--hb-muted);
        background:transparent; min-width:0; }
      .views button[aria-pressed=true] { color:var(--primary-text-color);
        background:color-mix(in srgb,var(--hb-accent) 15%,transparent); font-weight:600; }
      .views button[aria-pressed=true] ha-icon { color:var(--hb-accent); }
      .views ha-icon { --mdc-icon-size:18px; }
      .views .alpha { padding:2px 6px; border-radius:5px; font-size:10px; font-weight:700;
        background:#ffdf91; color:#5f3900; letter-spacing:.04em; text-transform:uppercase; }
      .recording { display:inline-flex; align-items:center; gap:6px; color:var(--hb-muted);
        font-size:13px; line-height:1.45; }
      .record-dot, .recording.active::before { content:""; width:8px; height:8px; flex:none;
        border-radius:50%; background:var(--hb-bad); }
      .row.capture { align-items:end; margin-bottom:14px; }
      .capture .recording { min-height:42px; }
      .capture #capture-duration { max-width:115px; }
      .row.scope { align-items:end; padding-top:14px; border-top:1px solid var(--divider-color,#ddd); }
      .scope label { max-width:540px; }
      .profile-form { display:grid; grid-template-columns:minmax(0,1.5fr) minmax(0,1fr) auto;
        gap:14px; align-items:end; margin-top:18px; }
      .profile-form input { font-family:ui-monospace,monospace; }
      .profile-form .source { grid-column:1/-1; }
      .profile-heading { display:flex; flex-wrap:wrap; align-items:center; gap:8px 18px; }
      .profile-heading h2 { margin:0; }
      .profile-heading button { min-height:36px; max-width:100%; }
      .profile .help { max-width:none; }
      .profile .catalog { margin-top:14px; }
      .catalog .row { align-items:end; }
      .catalog summary { font-weight:500; }
      .catalog .meta { margin:12px 0 4px; overflow-wrap:anywhere; }
      .profile .cycle { display:grid; grid-template-columns:minmax(8em,1fr) 3fr; gap:4px 16px;
        padding:10px 0; border-top:1px solid var(--divider-color,#ddd); overflow-wrap:anywhere; }
      .cycle-line { display:grid; grid-template-columns:minmax(6em,2fr) 1fr 1fr;
        gap:10px; padding:4px 0; font-variant-numeric:tabular-nums; }
      .cycle small { display:block; line-height:1.55; color:var(--hb-muted); }
      @media (max-width:620px) { .profile .cycle { grid-template-columns:1fr; } }
      .profile #model-result button { max-width:100%; }
      .profile button ha-icon { --mdc-icon-size:18px; }
      .profile .result { border-top:1px solid var(--divider-color,#ddd); padding-top:16px; margin-top:20px; }
      .row { display:flex; flex-wrap:wrap; gap:10px; align-items:center; }
      .row > label { flex:1 1 160px; }
      .row.tight > label { flex:0 1 auto; }
      label { display:grid; gap:6px; font-size:.9rem; min-width:0; }
      input,select,textarea { width:100%; max-width:100%; min-width:0; min-height:42px; padding:9px 10px;
        border:1px solid var(--divider-color,#ddd); border-radius:6px; font:inherit;
        color:var(--primary-text-color,#212121); background:var(--card-background-color,#fff); }
      textarea { resize:vertical; min-height:132px; font:14px/1.5 ui-monospace,monospace; }
      button { min-height:42px; }
      button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,
      summary:focus-visible { outline:2px solid var(--hb-accent); outline-offset:3px; }
      input[type=checkbox] { width:20px; min-height:20px; margin:0; }
      .check { display:flex; align-items:center; gap:8px; }
      .meta { display:flex; flex-wrap:wrap; gap:8px 18px; color:var(--hb-muted); font-size:.86rem; }
      .account .ok { color:var(--hb-ok); } .account .bad { color:var(--hb-bad); }
      .help { color:var(--hb-muted); font-size:.85rem; max-width:76ch; }
      .error { border-left:3px solid var(--hb-bad); padding:10px 12px; margin:0 0 16px; overflow-wrap:anywhere; }
      .journal-tools { margin-top:14px; }
      .journal { max-height:72vh; overflow:auto; overflow-anchor:none; margin-top:14px; }
      details { border-top:1px solid var(--divider-color,#ddd); }
      summary { cursor:pointer; padding:12px 0; line-height:1.5; overflow-wrap:anywhere; }
      .event-line { display:inline; font-size:.88rem; }
      time { color:var(--hb-muted); margin-right:8px; font-variant-numeric:tabular-nums; }
      .target { display:block; color:var(--hb-muted); font-size:.8rem; overflow-wrap:anywhere; }
      .details { padding:0 0 14px; animation:hb-reveal 160ms ease-out; }
      .body-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
      .pair { display:grid; gap:12px; }
      pre { white-space:pre-wrap; overflow-wrap:anywhere; font:12px/1.55 ui-monospace,monospace;
        background:var(--secondary-background-color,#f5f5f5); padding:12px; border-radius:6px;
        margin:0; max-height:300px; overflow:auto; }
      .value-row { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr) auto;
        gap:8px; align-items:center; padding:6px 0; border-top:1px solid var(--divider-color,#ddd);
        font-size:.8rem; overflow-wrap:anywhere; }
      .value-row code { white-space:pre-wrap; overflow-wrap:anywhere; }
      .values { margin-top:8px; }
      .result { margin-top:12px; animation:hb-reveal 160ms ease-out; }
      .form { display:grid; gap:12px; }
      .request-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:28px; }
      .request-grid .form { min-width:0; align-content:start; }
      .request-grid .body-head h3 { margin:0; }
      .request-grid pre { padding:16px; font-size:14px; border-left:3px solid var(--hb-accent); }
      .request-grid .check { display:flex; flex-direction:row; overflow-wrap:anywhere; }
      .request-grid .check input { flex:none; }
      .parameter { display:grid; grid-template-columns: minmax(0,1fr) minmax(100px,.78fr);
        align-items:center; gap:8px; padding:9px 0; border-top:1px solid var(--divider-color,#ddd); }
      .parameter small { display:block; font:12px/1.5 ui-monospace,monospace; color:var(--hb-muted); }
      .parameter input[aria-invalid=true] { border-color:var(--hb-bad); }
      .request-footer { margin-top:18px; padding-top:16px; border-top:1px solid var(--divider-color,#ddd); }
      .request-footer span { flex:1 1 270px; }
      @media (max-width:760px) {
        .request-grid { grid-template-columns:minmax(0,1fr); gap:12px; }
        .request-footer button { flex:1 1 auto; }
      }
      @media (max-width:440px) {
        .parameter { grid-template-columns:minmax(0,1fr); }
      }
      .caption { margin:10px 0 0; align-items:center; }
      .empty { color:var(--hb-muted); padding:22px 0; line-height:1.6; }
      .filters { display:grid; grid-template-columns:2fr repeat(3,minmax(0,1fr)); gap:12px; margin:16px 0; }
      @keyframes hb-reveal { from { opacity:0; transform:translateY(3px); } to { opacity:1; transform:none; } }
      @media (max-width:950px) {
        .account { grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px; }
        .account label { grid-column:1/-1; }
        .account details { padding:0; border:none; }
        .filters { grid-template-columns:repeat(3,minmax(0,1fr)); }
        .filters .search { grid-column:1/-1; }
        .journal { max-height:60vh; }
      }
      @media (max-width:700px) {
        .views { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); margin-bottom:12px; }
        .views button { justify-content:start; text-align:left; font-size:13px; padding:8px; }
        #view-lab { flex-wrap:wrap; row-gap:3px; }
        .capture .recording { min-height:0; flex-basis:100%; }
        .profile-form { grid-template-columns:minmax(0,1.4fr) minmax(0,1fr); gap:12px; }
        .profile-form button { grid-column:1/-1; }
        .row.capture, .row.journal-tools { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); }
        .capture label, .capture .recording, .journal-tools button:last-child { grid-column:1/-1; }
        .capture label { display:flex; align-items:center; gap:12px; }
        .capture .recording { grid-row:2; }
        .capture button, .journal-tools button { padding:8px; overflow-wrap:anywhere; }
        .account { padding:14px; grid-template-columns:minmax(0,1fr); gap:10px; }
        .account details { padding-top:10px; border-top:1px solid var(--divider-color,#ddd); }
        .account summary .meta { font-size:12px; }
        .account summary { padding:5px 0; }
        .scope button { flex:1 1 auto; }
      }
      @media (max-width:480px) { .surface { padding:14px; } .filters { grid-template-columns:1fr; }
        input,select,textarea { font-size:16px; }
        .row > label { flex-basis:100%; } .value-row { grid-template-columns:minmax(0,1fr) auto; }
        .value-row > span { grid-column:1/-1; } }
      @media (prefers-reduced-motion:reduce) { *,*::before,*::after { animation:none !important; transition:none !important; } }
    `];
  }

  get t() { return translator(this.hass); }
  get _visible() { return this.isConnected && this.hass?.user?.is_admin && document.visibilityState === "visible"; }
  get _topic() { return this._topicChoice === "custom" ? this._customTopic : this._topicChoice; }
  get _device() { return this._info?.devices?.find(d => d.device_ref === this._deviceRef); }

  connectedCallback() {
    super.connectedCallback();
    document.addEventListener("visibilitychange", this._visibility);
    this._syncPolling();
  }
  disconnectedCallback() {
    super.disconnectedCallback();
    document.removeEventListener("visibilitychange", this._visibility);
    this._invalidate();
    this._running = false;
  }
  updated(changed) { if (changed.has("hass")) this._syncPolling(); }
  _invalidate() {
    clearTimeout(this._timer); this._timer = null;
    this._context++; this._readContext = null; this._busy = {};
  }
  _syncPolling() {
    if (!this._visible) {
      if (this._running) this._invalidate();
      this._running = false;
      return;
    }
    this._running = true;
    if (this._timer === null && this._readContext !== this._context) this._schedule();
  }
  _schedule() {
    if (!this._visible || this._timer !== null) return;
    const delay = Math.max(0, 2000 - (performance.now() - this._lastRead));
    this._timer = setTimeout(() => { this._timer = null; void this._poll(); }, delay);
  }
  _current(context, entry) { return this._visible && context === this._context && entry === this._entry; }
  async _call(service, data) {
    const result = await this.hass.callWS({type:"call_service", domain:"holabrain", service,
      service_data:data, return_response:true});
    if (!result?.response) throw new Error(this.t("debug_no_response"));
    return result.response;
  }
  async _poll() {
    if (!this._visible || this._readContext === this._context) return;
    const context = this._context, entry = this._entry, revision = this._captureRevision;
    this._readContext = context; this._lastRead = performance.now();
    try {
      const data = entry ? {config_entry_id:entry, after:this._cursor, limit:200,
        ...(this._generation ? {generation:this._generation} : {})} : {};
      // Piggyback on one regular account read, preserving the journal's polling cadence.
      if (entry && this._view === "profile" && this._catalogOpen && this._catalog === null) {
        data.include_catalog = true;
      }
      const info = await this._call("debug_info", data);
      if (!this._current(context, entry) || revision !== this._captureRevision) return;
      this._entries = info.entries || this._entries;
      this._pollError = "";
      if (!entry) {
        const first = this._entries.find(e => e.loaded);
        if (first) this._selectEntry(first.entry_id);
        return;
      }
      this._info = info;
      if (data.include_catalog && this._catalogOpen) {
        this._catalog = Array.isArray(info.catalog) ? info.catalog : [];
      }
      if (this._draft?.id && !info.devices?.some(d => d.device_id === this._draft.id)) {
        this._draft = {...this._draft, id:"", schema:null, parameters:{}, confirmed:false, result:null};
      }
      const page = info.journal || {};
      if (page.reset || (this._generation && page.generation !== this._generation)) {
        this._events = []; this._expanded = {};
      }
      const events = new Map(this._events.map(e => [e.id,e]));
      for (const event of page.events || []) events.set(event.id,event);
      this._events = [...events.values()].sort((a,b) => a.id-b.id).slice(-1000);
      this._cursor = page.next_cursor ?? this._cursor;
      this._generation = page.generation || null;
      if (this._topicChoice !== "custom" && !info.topics?.some(t => t.topic === this._topicChoice)) {
        this._topicChoice = info.topics?.[0]?.topic || "custom";
      }
      const devices = info.devices || [];
      // null means no initial choice yet. An explicit "" means all devices or manual input.
      if (this._deviceRef === null && devices.length) {
        this._deviceRef = devices.length === 1 ? devices[0].device_ref : "";
      } else if (this._deviceRef && !this._device) {
        this._deviceRef = ""; this._snapshot = null;
      }
      if (this._profileRef === null && devices.length) {
        this._fillModel(devices.length === 1 ? devices[0] : null);
      } else if (this._profileRef && !devices.some(d => d.device_ref === this._profileRef)) {
        this._profileRef = "";
        this._details = null;
      }
      if (!this._paused && page.events?.length) {
        await this.updateComplete;
        if (this._current(context,entry)) this.renderRoot.querySelector(".journal")?.scrollTo({top:0});
      }
    } catch (error) {
      if (this._current(context,entry)) this._pollError = String(error.message || error);
    } finally {
      if (context === this._context) { this._readContext = null; this._schedule(); }
    }
  }
  _selectEntry(entry) {
    this._details = null;
    this._draft = null;
    this._invalidate(); this._entry = entry; this._info = null; this._events = [];
    this.dispatchEvent(new CustomEvent("hb-account", {detail:entry}));
    this._cursor = 0; this._generation = null; this._expanded = {}; this._openedModel = "";
    this._deviceRef = null; this._profileRef = null; this._search = ""; this._error = ""; this._pollError = "";
    this._topicChoice = ""; this._customTopic = ""; this._payload = "{}"; this._qos = 0; this._retain = false;
    this._model = ""; this._modelType = "0xE1"; this._modelResult = null;
    this._catalog = null; this._catalogOpen = false; this._catalogFilter = "";
    this._publishResult = null; this._snapshot = null; this._schedule();
  }
  async _perform(service, data, kind, accept) {
    if (!this._visible || !this._entry || this._busy[kind]) return;
    const context = this._context, entry = this._entry;
    this._busy = {...this._busy,[kind]:true}; this._error = "";
    try {
      const result = await this._call(service,{config_entry_id:entry,...data});
      if (this._current(context,entry)) accept(result);
    } catch (error) {
      if (this._current(context,entry)) this._error = String(error.message || error);
    } finally {
      if (this._current(context,entry)) this._busy = {...this._busy,[kind]:false};
    }
  }
  _capture(action) {
    if (action === "start" && this._info?.capture?.active) return;
    return this._perform("debug_capture",{action,duration_minutes:this._duration},"capture",result => {
      this._captureRevision++;
      this._info = {...this._info,capture:result};
      if (action === "clear") { this._events = []; this._cursor = 0; this._generation = null; this._expanded = {}; }
    });
  }
  get _publishError() {
    if (!this._topic || bytes(this._topic)>1024 || /[\0+#]/u.test(this._topic)) return this.t("debug_invalid_topic");
    if (bytes(this._payload)>65536) return this.t("debug_payload_size");
    if (this._format === "json") {
      try { JSON.parse(this._payload); } catch { return this.t("debug_invalid_json"); }
    }
    return "";
  }
  _send() {
    if (this._publishError || !this._info?.status?.mqtt_connected) return;
    this._publishResult = null;
    return this._perform("mqtt_publish",{topic:this._topic,payload:this._payload,payload_format:this._format,
      qos:this._qos,retain:this._retain},"publish",result => { this._publishResult = result; });
  }
  _fillModel(device) {
    this._details = null;
    this._profileRef = device?.device_ref || "";
    this._model = device?.model || "";
    this._modelType = device?.device_type || "0xE1";
    this._modelResult = null;
  }
  _editModel(field, value) {
    this._details = null;
    this._profileRef = "";
    this[field] = value;
    this._modelResult = null;
  }
  _inspect() {
    this._modelResult = null;
    return this._perform("inspect_model",{model:this._model.trim().toUpperCase(),device_type:this._modelType.trim()},
      "inspect",result => { this._modelResult = result; });
  }
  _snapshotSlot(slot) {
    if (!this._device?.device_id) return;
    const device_id = this._device.device_id;
    return this._perform("capture_snapshot",{device_id,slot},"snapshot", result => {
      if (this._device?.device_id === device_id) this._snapshot = result;
    });
  }
  _export() {
    return this._perform("debug_info",{export:true},"export",result => {
      const blob = new Blob([json(result)],{type:"application/json"});
      const url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url; link.download = `holabrain-debug-${new Date().toISOString().replaceAll(":","-")}.json`;
      link.click(); setTimeout(() => URL.revokeObjectURL(url),0);
    });
  }
  _date(value) { const date = new Date(value); return value && !Number.isNaN(date.valueOf()) ? date.toLocaleString(this.hass?.locale?.language || "en") : "—"; }
  _copy(value) { return html`<holabrain-copy-button .value=${value} .hass=${this.hass}></holabrain-copy-button>`; }
  _leaves(value, path="", result=[], depth=0) {
    if (result.length>=80 || depth>6) return result;
    if (value !== null && typeof value === "object") {
      for (const [key,child] of Object.entries(value)) this._leaves(child,path ? `${path}.${key}` : key,result,depth+1);
    } else result.push([path,value]);
    return result;
  }
  _values(value) {
    return html`<details class="values"><summary>${this.t("debug_copy_values")}</summary>
      ${this._leaves(value).map(([key,item]) => html`<div class="value-row"><span>${key}</span>
        <code>${typeof item === "string" ? item : json(item)}</code>${this._copy(item)}</div>`)}</details>`;
  }
  _body(event) {
    if (!event) return html`<p class="help">${this.t("debug_waiting_pair")}</p>`;
    const hasBody = Object.hasOwn(event,"body");
    const bodylessControl = event.transport === "mqtt" && ["pingreq", "pingresp"].includes(event.kind);
    return html`<div><div class="body-head"><h4>${this.t(`debug_${event.kind}`)}</h4>
      ${hasBody ? this._copy(event.body) : nothing}</div>
      <div class="meta">${event.status_code ? html`<span>HTTP ${event.status_code}</span>` : nothing}
        ${event.business_code !== undefined ? html`<span>${this.t("debug_business_code")}: ${event.business_code}</span>` : nothing}
        ${event.data_size !== undefined ? html`<span>${event.data_size} B</span>` : nothing}</div>
      ${hasBody ? html`<pre>${json(event.body)}</pre>${this._values(event.body)}` :
        html`<p class="help">${this.t(bodylessControl ? "debug_control_no_body" : event.truncated ? "debug_truncated" : "debug_body_omitted")} ${event.body_format || ""}</p>`}</div>`;
  }
  _groups() {
    const groups = new Map();
    for (const event of this._events) {
      const id = event.exchange_id || `event-${event.id}`;
      if (!groups.has(id)) groups.set(id,{id,events:[]});
      groups.get(id).events.push(event);
    }
    const search = this._search.toLowerCase();
    const inScope = event => {
      if (!this._deviceRef) return true;
      if (event.device_ref) return event.device_ref === this._deviceRef;
      if (event.model) return event.model === this._device?.model;
      // The single-device default must not hide account-level transport events.
      return this._info?.devices?.length === 1;
    };
    return [...groups.values()].filter(group => group.events.some(event =>
      (!this._transport || event.transport===this._transport) && (!this._direction || event.direction===this._direction) &&
      (!this._level || event.level===this._level) && inScope(event)
    ) && (!search || json(group.events).toLowerCase().includes(search))).reverse();
  }
  _toggle(id, open) {
    const entries = Object.entries({...this._expanded,[id]:open}).slice(-1000);
    this._expanded = Object.fromEntries(entries);
  }
  _journal() {
    const t = this.t, groups = this._groups(), capture = this._info?.capture;
    return html`<section class="surface"><h2>${t("debug_journal")}</h2>
      <div class="row tight capture"><label>${t("debug_duration")}<input id="capture-duration" type="number" min="1" max="60"
        .value=${String(this._duration)} @input=${e=>this._duration=Number(e.target.value)}></label>
        <button id="start-capture" ?disabled=${!this._entry || this._info?.capture?.active || this._busy.capture || !Number.isInteger(this._duration) || this._duration<1 || this._duration>60}
          @click=${()=>this._capture("start")}>${t("debug_start")}</button>
        <button id="stop-capture" ?disabled=${!this._info?.capture?.active || this._busy.capture}
          @click=${()=>this._capture("stop")}>${t("debug_stop")}</button>
        <span class="recording ${capture?.active?"active":""}" role="status">${t("debug_recording")}:
          ${capture?.active?`${t("debug_on")} ${this._date(capture.expires_at)}`:t("debug_off")}</span>
      </div>
      <div class="row scope">
        <label>${t("debug_device")}<select id="device" @change=${e=>{
          this._deviceRef=e.target.value; this._snapshot=null;
        }}>
          <option value="" ?selected=${!this._deviceRef}>${t("debug_all_devices")}</option>
          ${(this._info?.devices || []).map(device=>html`
            <option value=${device.device_ref} ?selected=${device.device_ref===this._deviceRef}>
              ${device.name} (${device.model})</option>`)}
        </select></label>
      <button id="snapshot-a" ?disabled=${!this._device?.device_id || this._busy.snapshot} @click=${()=>this._snapshotSlot("a")}>${t("debug_snapshot_a")}</button>
      <button id="snapshot-b" ?disabled=${!this._device?.device_id || this._busy.snapshot} @click=${()=>this._snapshotSlot("b")}>${t("debug_snapshot_b")}</button></div>
      ${this._device ? html`<div class="caption meta"><span>${this._device.model} ${this._copy(this._device.model)}</span>
        <span>${this._device.device_type} ${this._copy(this._device.device_type)}</span>
        <span>${t("debug_source")}: ${this._device.freshness?.state_source || "—"}</span>
        <span>${this._date(this._device.freshness?.last_status_at)}</span></div>`:nothing}
      ${this._snapshot?html`<p role="status">${t("debug_snapshot_saved")}: ${this._snapshot.slot.toUpperCase()} — ${this._date(this._snapshot.captured_at)}</p>`:nothing}
      <div class="row journal-tools">
        <button id="clear-capture" ?disabled=${!this._entry || this._busy.capture} @click=${()=>this._capture("clear")}>${t("debug_clear")}</button>
        <button id="export-journal" ?disabled=${!this._entry || this._busy.export} @click=${()=>this._export()}>${t("debug_export")}</button>
        <button id="pause-scroll" aria-pressed=${String(this._paused)} @click=${()=>this._paused=!this._paused}>${t(this._paused?"debug_resume_scroll":"debug_pause_scroll")}</button></div>
      <div class="filters"><label class="search">${t("debug_search")}<input id="search" type="search" .value=${this._search} @input=${e=>this._search=e.target.value}></label>
        ${[["transport",["http","mqtt","sse"]],["direction",["in","out","internal"]],["level",["debug","error"]]].map(([key,values])=>html`
          <label>${t(`debug_${key}`)}<select id=${`${key}-filter`} .value=${this[`_${key}`]} @change=${e=>this[`_${key}`]=e.target.value}>
            <option value="">${t("debug_all")}</option>${values.map(value=>html`<option value=${value}>${value}</option>`)}</select></label>`)}</div>
      <div class="meta"><span>${t("debug_events")}: ${this._events.length}/1000</span><span>${t("debug_dropped")}: ${this._info?.journal?.dropped || 0}</span></div>
      <p class="help">${t("debug_capture_help")}</p>
      <div class="journal">${groups.length ? groups.map(group=>{
        const first = group.events.find(e=>e.kind==="request") || group.events[0];
        const pair = !!first.exchange_id, open = !!this._expanded[group.id] || (this._openedModel && first.model===this._openedModel);
        return html`<details class=${pair?"exchange":"event"} ?open=${open} @toggle=${e=>this._toggle(group.id,e.target.open)}>
          <summary><span class="event-line"><time>${this._date(first.at)}</time>${first.transport.toUpperCase()} ${pair?t("debug_exchange"):first.transport==="sse"?t(`debug_${first.kind}`):first.kind}
            ${first.model || ""}</span><span class="target">${first.path || first.topic || ""}</span></summary>
          ${open ? html`<div class="details pair">${pair ? html`${this._body(group.events.find(e=>e.kind==="request"))}${this._body(group.events.find(e=>e.kind!=="request"))}` : this._body(first)}</div>` : nothing}
        </details>`;
      }) : html`<p class="empty">${t(this._events.length?"debug_no_matches":"debug_empty")}</p>`}</div></section>`;
  }
  _mqtt() {
    const t = this.t;
    return html`<section class="surface"><h2>${t("debug_mqtt")}</h2><div class="form">
      <label>${t("debug_topic")}<select id="topic-choice" .value=${this._topicChoice} @change=${e=>this._topicChoice=e.target.value}>
        ${(this._info?.topics || []).map(item=>html`<option value=${item.topic}>${item.topic} (${item.channel || item.source})</option>`)}
        <option value="custom">${t("debug_custom_topic")}</option></select></label>
      ${this._topicChoice==="custom" ? html`<label>${t("debug_custom_topic")}<input id="topic-custom" .value=${this._customTopic} @input=${e=>this._customTopic=e.target.value}></label>` : nothing}
      <div class="body-head"><span class="help">${this._topic}</span>${this._copy(this._topic)}</div>
      <div class="row"><label>${t("debug_format")}<select id="payload-format" .value=${this._format} @change=${e=>this._format=e.target.value}>
        <option value="json">JSON</option><option value="text">${t("debug_text")}</option></select></label>
        <label>QoS<select id="qos" .value=${String(this._qos)} @change=${e=>this._qos=Number(e.target.value)}>
          ${[0,1,2].map(qos=>html`<option value=${String(qos)}>${qos}</option>`)}</select></label>
        <label class="check"><input id="retain" type="checkbox" .checked=${this._retain} @change=${e=>this._retain=e.target.checked}>Retain</label></div>
      <label>${t("debug_payload")}<textarea id="payload" spellcheck="false" .value=${this._payload} @input=${e=>this._payload=e.target.value}></textarea></label>
      <div class="help" aria-live="polite">${this._publishError || `${bytes(this._payload)} / 65536 B`}</div>
      <p class="help">${t("debug_publish_help")}</p>
      <button id="send" class="primary" ?disabled=${!this._entry || !this._info?.status?.mqtt_connected || !!this._publishError || this._busy.publish}
        @click=${()=>this._send()}>${t(this._busy.publish?"debug_sending":"debug_send")}</button>
      ${this._publishResult ? html`<div class="result" role="status">${t(`debug_${this._publishResult.delivery}`)}
        <span class="help">MID ${this._publishResult.mid}; QoS ${this._publishResult.qos}</span></div>` : nothing}
    </div></section>`;
  }
  _catalogPicker() {
    const t = this.t;
    const query = this._catalogFilter.trim().toLowerCase();
    const rows = [];
    for (const row of this._catalog || []) {
      if ([row.device_type, row.name, row.category].some(v=>v?.toLowerCase().includes(query))) {
        rows.push(row);
      } else {
        const models = row.models.filter(sn8=>sn8.toLowerCase().includes(query));
        if (models.length) rows.push({...row, models});
      }
    }
    const selected = rows.find(row=>row.device_type === this._modelType);
    const busy = this._busy.inspect;
    return html`<details id="cloud-catalog" class="catalog" ?open=${this._catalogOpen}
      @toggle=${e=>{
        this._catalogOpen = e.currentTarget.open;
        if (!this._catalogOpen) this._catalog = null;
      }}>
      <summary id="catalog-toggle">${t("debug_catalog")}</summary>
      ${!this._catalogOpen ? nothing : !this._catalog ? html`
        <p role="status">${t("debug_loading")}</p>` : !this._catalog.length ? html`
        <p class="help" id="catalog-empty">${t("debug_catalog_empty")}</p>` : html`
        <div class="row">
          <label>${t("debug_catalog_filter")}
            <input id="catalog-filter" type="search" .value=${this._catalogFilter}
              @input=${e=>this._catalogFilter=e.target.value}>
          </label>
          <label>${t("debug_model_type")}
            <select id="catalog-type" ?disabled=${busy || !rows.length}
              @change=${e=>this._fillModel({device_type:e.target.value})}>
              <option value="" disabled ?selected=${!selected}>${t("debug_catalog_type")}</option>
              ${rows.map(row=>html`<option value=${row.device_type} ?selected=${row===selected}>
                ${row.device_type} ${row.name} (${row.models.length})</option>`)}
            </select>
          </label>
          <label>${t("debug_model_code")}
            <select id="catalog-model" ?disabled=${busy || !selected?.models.length}
              @change=${e=>this._fillModel({device_type:selected.device_type, model:e.target.value})}>
              <option value="" disabled ?selected=${!selected?.models.includes(this._model)}>
                ${t("debug_catalog_model")}</option>
              ${selected?.models.map(model=>html`<option value=${model}
                ?selected=${model===this._model}>${model}</option>`)}
            </select>
          </label>
        </div>
        <div class="meta" role="status" id="catalog-meta">
          ${!rows.length ? t("debug_catalog_no_match") : selected ? html`
            <span>${t(selected.supported ? "debug_catalog_mapped" : "debug_catalog_unmapped")}
              ${selected.category || ""}</span>
            <span>${t("debug_catalog_bound")} ${selected.bound_count}</span>
          ` : nothing}
        </div>
        <p class="help">${t("debug_catalog_help")}</p>`}
    </details>`;
  }

  _inspector() {
    const t = this.t, valid = /^[A-Za-z0-9]{8}$/u.test(this._model.trim()) && /^0x[0-9a-f]{2}$/iu.test(this._modelType.trim());
    const devices = this._info?.devices || [];
    const busy = this._busy.inspect;
    return html`<section class="surface profile">
      <div class="profile-heading"><h2>${t("debug_model")}</h2>
        ${devices.length===1 && this._profileRef==="" ? html`
          <button id="reset-model" ?disabled=${busy} @click=${()=>this._fillModel(devices[0])}>
            <ha-icon icon="mdi:restore"></ha-icon>${t("debug_restore_model")} · ${devices[0].model}
          </button>` : nothing}
      </div>
      <p class="help">${t("debug_model_help")}</p>
      ${this._entry ? this._catalogPicker() : nothing}
      <form class="profile-form" @submit=${e=>{
        e.preventDefault();
        if (this._entry && valid && !busy) this._inspect();
      }}>
        ${devices.length>1 ? html`<label class="source">${t("debug_fill_from")}
          <select id="profile-device" ?disabled=${busy}
            @change=${e=>this._fillModel(devices.find(d=>d.device_ref===e.target.value))}>
            <option value="" ?selected=${!this._profileRef}>${t("debug_manual_model")}</option>
            ${devices.map(d=>html`<option value=${d.device_ref} ?selected=${d.device_ref===this._profileRef}>
              ${d.name} · ${d.model}</option>`)}
          </select></label>` : nothing}
        <label>${t("debug_model_code")}
          <input id="model" maxlength="8" spellcheck="false" .value=${this._model}
            ?disabled=${busy} @input=${e=>this._editModel("_model", e.target.value)}>
        </label>
        <label>${t("debug_model_type")}
          <input id="model-type" spellcheck="false" .value=${this._modelType}
            ?disabled=${busy} @input=${e=>this._editModel("_modelType", e.target.value)}>
        </label>
        <button id="inspect" type="submit" class="primary" ?disabled=${!this._entry || !valid || busy}>
          <ha-icon icon="mdi:cloud-search-outline"></ha-icon>${t(busy?"debug_loading":"debug_inspect")}
        </button>
      </form>
      ${applianceInspector(this,devices.find(d=>d.device_ref===this._profileRef))}
      ${this._modelResult ? html`<div id="model-result" class="result" role="status"><div class="body-head"><h3>${this._modelResult.model}</h3>${this._copy(this._modelResult)}</div>
        <p class="help">${this._date(this._modelResult.queried_at)} · ${t("debug_catalog_note")}</p><pre>${json(this._modelResult.profile)}</pre>${this._values(this._modelResult.profile)}
        <button id="open-model-exchange" @click=${()=>{this._view="journal";this._transport="";this._direction="";this._level="";
          this._deviceRef="";this._snapshot=null;this._search=this._modelResult.model;this._openedModel=this._modelResult.model;}}>${t("debug_open_exchange")}</button></div>` : nothing}
    </section>`;
  }
  render() {
    if (!this.hass?.user?.is_admin) return nothing;
    const t = this.t, status = this._info?.status, capture = this._info?.capture;
    const tools = [
      ["entities", "diagnostics_entities", "mdi:format-list-bulleted"],
      ["journal", "debug_journal", "mdi:swap-vertical"],
      ["requests", "cmd_title", "mdi:code-json"],
      ["mqtt", "debug_mqtt", "mdi:console"],
      ["profile", "diagnostics_profile", "mdi:chip"],
      ["lab", "diagnostics_lab", "mdi:flask-outline"]
    ];
    const sse = status?.sse;
    return html`<section class="surface account" aria-label=${t("debug_title")}>
      <label>${t("debug_account")}<select id="account" .value=${this._entry} @change=${e=>this._selectEntry(e.target.value)}>
        ${!this._entry?html`<option value="">${t("debug_loading")}</option>`:nothing}
        ${this._entries.map(entry=>html`<option value=${entry.entry_id} ?disabled=${!entry.loaded}>${entry.title}${entry.loaded?"":` (${t("debug_not_loaded")})`}</option>`)}</select></label>
      ${sse ? html`<details>
        <summary><strong id="sse-status" class=${sse.connected?"ok":sse.state==="retry"?"bad":""}>
          SSE · ${t(`debug_sse_${sse.state}`)}</strong>
          <div class="meta"><span id="sse-messages">${t("debug_sse_messages")}: ${sse.accepted}/${sse.received}</span></div>
        </summary>
        <div class="meta"><span>${t("debug_sse_last")}: ${this._date(sse.last_event)}</span>
          <span>Heartbeat: ${this._date(sse.last_heartbeat)}</span>
          <span>${t("cmd_connections")}: ${sse.connections ?? 0}</span>
          <span>${t("cmd_disconnect")}: ${sse.last_disconnect ? t("cmd_"+sse.last_disconnect) : "—"}</span>
          <span>${t("debug_sse_confirm")}: ${sse.confirmations}</span>
          <span>${t("debug_sse_duplicate")}: ${sse.duplicates ?? 0}</span>
          <span>${t("debug_sse_stale")}: ${sse.stale ?? 0}</span>
          <span>${t("debug_sse_reordered")}: ${sse.accepted_below_cursor ?? 0}</span>
          <span>${t("debug_rejected")}: ${sse.rejected}</span>
        </div></details>` : nothing}
      ${status ? html`<details>
        <summary><strong class=${status.mqtt_connected?"ok":"bad"}>MQTT · ${t(status.mqtt_connected?"debug_connected":"debug_disconnected")}</strong>
          ${status.mqtt ? html`<div class="meta">
            <span id="mqtt-messages">${t("debug_mqtt_messages")}: ${status.mqtt.messages_received}</span>
          </div>` : nothing}
        </summary>
        <div class="meta">
          ${status.mqtt ? html`<span id="mqtt-subscriptions">${t("debug_subscriptions")}: ${status.mqtt.subscriptions.acknowledged}/${status.mqtt.subscriptions.requested}
            (${t("debug_pending")}: ${status.mqtt.subscriptions.pending}, ${t("debug_rejected")}: ${status.mqtt.subscriptions.rejected})</span>` : nothing}
          <span>${t("debug_last_status")}: ${this._date(status.last_push)}</span>
          <span>${t("debug_certificate")}: ${this._date(status.certificate?.expires_at)}</span>
        </div></details>` : t(this._entry?"debug_loading":"debug_choose_account")}
    </section>
    <div class="views" role="group" aria-label=${t("diagnostics_tools")}>
      ${tools.map(([key,label,icon])=>html`<button id=${`view-${key}`} aria-pressed=${String(this._view===key)}
          @click=${()=>{
            if (this._view === key) return;
            this._view = key;
            if (key === "requests") openRequests(this);
          }}><ha-icon icon=${icon}></ha-icon>${t(label)}
          ${key==="lab" ? html`<span class="alpha">Alpha</span>` : nothing}
          ${key==="journal" && capture?.active ? html`<span class="record-dot" role="img"
            aria-label=${t("debug_active")} title=${t("debug_active")}></span>` : nothing}</button>`)}
    </div>
    ${this._error || this._pollError ? html`<div class="error" role="alert">${this._error || this._pollError}</div>` : nothing}
    <div ?hidden=${this._view!=="entities"}><slot></slot></div>
    <div ?hidden=${this._view!=="journal"}>${this._journal()}</div>
    ${this._view==="requests" ? requestBuilder(this) : nothing}
    <div class="stack" ?hidden=${this._view!=="mqtt"}>${this._mqtt()}</div>
    <div ?hidden=${this._view!=="profile"}>${this._inspector()}</div>
    ${this._view==="lab" ? html`<holabrain-laboratory .hass=${this.hass}
      .entry=${this._entry}></holabrain-laboratory>` : nothing}`;
  }
}

define("holabrain-debug-panel", HolabrainDebugPanel);
