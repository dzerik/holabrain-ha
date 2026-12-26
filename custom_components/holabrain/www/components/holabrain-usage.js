/** Appliance reports shared by all metered categories. */
import { css, html, LitElement, nothing, define } from "../lit-base.js";
import { surfaces, controls } from "../styles.js";
import { formatState } from "../ha-registry.js";
import { amount, average, dateAt, observedCycles, series } from "./usage-data.js";
import { usageLabels } from "./usage-i18n.js";

const METRICS = ["energy", "water"];

function visible(hass, device, role) {
  const id = device.roles?.[role];
  const entry = hass.entities?.[id];
  if (!id || entry?.hidden || entry?.hidden_by) return null;
  // The registry excludes observed cycles from generic device controls.
  if (role !== "observed_cycles" && !device.visibleEntityIds?.includes(id)) return null;
  const state = hass.states?.[id];
  return state?.attributes && state.state !== "unavailable" ? state : null;
}

function price(locale, currency, value) {
  if (!amount(value) || !/^[A-Z]{3}$/.test(currency)) return "";
  return new Intl.NumberFormat(locale, {style:"currency", currency}).format(value);
}

class HolabrainUsage extends LitElement {
  static properties = {
    hass:{attribute:false}, devices:{attribute:false}, _selection:{state:true},
    _period:{state:true}, _action:{state:true},
  };

  constructor() {
    super();
    this._selection = {};
  }

  static styles = [surfaces, controls, css`
    :host { display:block; min-width:0; color:var(--primary-text-color);
      font-variant-numeric:tabular-nums; container-type:inline-size; }
    article { margin-top:16px; }
    .toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:8px 18px; }
    .periods { display:flex; border-radius:10px; padding:3px;
      background:var(--divider-color,#dce3e9); }
    .periods button { border:none; min-height:38px; }
    .periods button[aria-pressed=false] { background:none; }
    .periods button[aria-pressed=true] { box-shadow:0 1px 3px #0001; }
    header, .actions { display:flex; flex-wrap:wrap; align-items:center;
      gap:8px 12px; justify-content:space-between; }
    .actions { justify-content:flex-start; margin-top:10px; }
    .message { flex-basis:100%; }
    [role=alert] { color:var(--hb-bad); }
    h2, h3, p { margin:0; font-size:inherit; }
    h2 { font-size:18px; font-weight:550; overflow-wrap:anywhere; }
    h3 { font-weight:500; display:flex; align-items:center; gap:7px; }
    p, .quiet { font-size:13px; color:var(--hb-muted); line-height:1.55; }
    .metrics { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(345px,100%),1fr));
      gap:22px 32px; }
    .metric { min-width:0; --ink:var(--energy-color-electricity,#bc741a); }
    [data-metric="water"] { --ink:var(--water-color,#078bae); }
    .metric ha-icon { color:var(--ink); --mdc-icon-size:19px; }
    .readout, .summary { display:flex; align-items:baseline; flex-wrap:wrap; gap:2px 10px; }
    .readout { margin:10px 0 5px; }
    .readout strong { font-size:21px; font-weight:550; margin-inline-start:auto; }
    .summary { margin-top:12px; font-size:14px; }
    .summary .quiet { margin-inline-end:auto; }
    .change { display:flex; gap:6px; justify-content:space-between; flex-wrap:wrap;
      margin-top:8px; }
    .graph { position:relative; }
    input[type=range] { opacity:0; position:absolute; inset:0; margin:0; width:100%;
      height:100%; cursor:ew-resize; z-index:1; }
    .bars { display:flex; align-items:end; height:108px; gap:2px;
      background:repeating-linear-gradient(to top, var(--divider-color,#ddd) 0 1px,
        transparent 1px 33.333%); }
    input:focus-visible + .bars { outline:2px solid var(--hb-accent); outline-offset:3px; }
    .bar { flex:1; height:100%; display:flex; align-items:end; justify-content:center; }
    .bar i { background:var(--ink); width:82%; max-width:32px; min-height:3px;
      border-radius:4px 4px 0 0; opacity:.5; }
    .bar.active { background:color-mix(in srgb,var(--ink) 9%,transparent); }
    .bar.active i { opacity:1; }
    .bar.missing i { background:none; border-top:2px dotted var(--hb-muted); }
    .ticks { display:flex; justify-content:space-between; margin-top:4px; font-size:12px; }
    .programmes h3, .average h3 { margin-bottom:5px; }
    .rank { display:grid; grid-template-columns:minmax(0,2fr) 3fr 3ch 5ch; align-items:center;
      gap:10px; font-size:14px; text-align:right; margin-top:10px; }
    .rank span:first-child { text-align:left; overflow-wrap:anywhere; }
    .track { height:7px; background:var(--divider-color,#ddd); border-radius:8px; }
    .track i { display:block; height:100%; background:var(--hb-accent); border-radius:inherit; }
    .average dl { display:flex; flex-wrap:wrap; gap:5px 16px; margin:8px 0; }
    .average dd { margin:2px 0; font-size:18px; font-weight:550; }
    @container (max-width:480px) {
      .section { padding:14px; }
      .readout strong { font-size:18px; }
    }
  `];

  _comparison(previous, point, unit, {locale, t, date}) {
    if (!amount(previous?.value) || !amount(point?.value)) return nothing;
    const delta = point.value - previous.value;
    const signed = new Intl.NumberFormat(locale, {signDisplay:"exceptZero"});
    const relative = new Intl.NumberFormat(locale, {
      style:"percent", signDisplay:"exceptZero", maximumFractionDigits:1,
    });
    const ratio = delta / previous.value;
    return html`<p class="change">
      <span>${t.vs} ${date(previous.key)}</span>
      <span>${signed.format(delta)} ${unit}${Number.isFinite(ratio)
        ? " (" + relative.format(ratio) + ")" : ""}</span>
    </p>`;
  }

  _cycles({device, cycles, day}, {t, locale, number}) {
    if (!cycles.total) return nothing;
    const role = ["program", "program_select", "cook_mode"]
      .find(key => visible(this.hass, device, key));
    const label = name => name
      ? role ? formatState(this.hass, device.roles[role], name) : name.replaceAll("_", " ")
      : t.unknown;
    const percent = new Intl.NumberFormat(locale, {style:"percent"});
    const values = [];
    for (const {key, state, slots} of day) {
      const sample = average(slots, cycles.days);
      if (sample) values.push({key, unit:state.attributes.history_unit, ...sample});
    }
    return html`<div class="section metrics">
      <section class="programmes">
        <h3>${t.programs}</h3>
        <p>${t.count} · ${cycles.total}</p>
        ${cycles.programs.map(([name, count]) => html`
          <div class="rank">
            <span>${label(name)}</span>
            <span class="track"><i style=${"width:" + 100 * count / cycles.total + "%"}></i></span>
            <span>${count}</span>
            <span class="quiet">${percent.format(count / cycles.total)}</span>
          </div>
        `)}
      </section>
      ${values.length ? html`<section class="average">
        <h3>${t.average}</h3>
        <dl>${values.map(({key, unit, value, cycles}) => html`
          <div><dt class="quiet">${t[key]}</dt><dd>${number.format(value)} ${t[unit] || unit}</dd>
            <span class="quiet">${t.sample} · ${cycles}</span></div>
        `)}</dl>
        <p>${t.caveat}</p>
      </section>` : nothing}
    </div>`;
  }

  _metric({key, state, slots}, ctx) {
    const {locale, t, number, date} = ctx;
    const attrs = state.attributes;
    const unit = t[attrs.history_unit] || attrs.history_unit || "";
    const id = state.entity_id;
    const selected = this._selection[id];
    const index = slots.findIndex(slot => slot.key === selected);
    const current = index < 0 ? slots.length - 1 : index;
    const point = slots[current];
    const peak = Math.max(0, ...slots.map(slot => slot.value || 0));
    const reading = amount(point?.value) ? number.format(point.value) + " " + unit : t.missing;
    const money = price(locale, attrs.currency, point?.cost);
    const hasTotal = state.state !== "unknown" && state.state !== "" && amount(Number(state.state));
    const range = slots.length > 1;
    return html`<section class="metric" data-metric=${key}>
      <h3><ha-icon icon=${key === "water" ? "mdi:water" : "mdi:lightning-bolt"}></ha-icon>
        ${t[key]}</h3>
      ${point ? html`
        <div class="readout"><span>${date(point.key)}</span><strong>${reading}</strong>${money}</div>
        <div class="graph" dir="ltr">
          ${range ? html`<input type="range" min="0" max=${slots.length - 1} .value=${String(current)}
            aria-label=${t[key] + ". " + t.axis}
            aria-valuetext=${[date(point.key), reading, money].join(" ")}
            @input=${event => {
              this._selection = {...this._selection, [id]:slots[event.target.value].key};
            }}>` : nothing}
          <div class="bars" aria-hidden="true">
            ${slots.map(({value}, i) => html`<span
              class="bar ${i === current ? "active" : ""} ${amount(value) ? "" : "missing"}">
              <i style=${"height:" + (peak && value ? 100 * value / peak : 0) + "%"}></i>
            </span>`)}
          </div>
        </div>
        ${range ? html`<div class="ticks quiet">
          <span>${date(slots[0].key)}</span>
          ${slots.length >= 8 ? html`<span>${date(slots[Math.floor(slots.length / 2)].key)}</span>` : nothing}
          <span>${date(slots.at(-1).key)}</span>
        </div>` : nothing}
        ${ctx.period === "month" ? this._comparison(slots[current - 1], point, unit, ctx) : nothing}
      ` : html`<p>${t.waiting}</p>`}
      ${hasTotal ? html`<div class="summary">
        <span class="quiet">${t.total}</span>
        <span>${formatState(this.hass, state.entity_id)}</span>
        ${price(locale, attrs.currency, attrs.period_cost)}
      </div>` : nothing}
    </section>`;
  }

  async _import(id) {
    if (!this.hass.user?.is_admin || this._action?.id !== id ||
        this._action.status !== "confirm" || !this.devices.some(device => device.id === id)) return;
    this._action = {id, status:"busy"};
    try {
      const {response} = await this.hass.callWS({
        type:"call_service", domain:"holabrain", service:"import_consumption_history",
        service_data:{device_id:id}, return_response:true,
      });
      if (!METRICS.every(key => Number.isInteger(response?.[key]?.imported) &&
          response[key].imported >= 0)) throw new Error("Missing history counts");
      this._action = {id, status:"saved", response};
    } catch {
      this._action = {id, status:"error"};
    }
  }

  _importControls({device, day}, {t}) {
    if (!this.hass.user?.is_admin || device.configEntries?.length > 1 ||
        !day.some(metric => metric.slots.length)) return nothing;
    const id = device.id;
    const active = this._action?.id === id ? this._action : null;
    if (active?.status === "confirm") return html`
      <div class="message">
        <p>${t.explain}</p>
        <div class="actions">
          <button data-cancel @click=${() => { this._action = null; }}>${t.cancel}</button>
          <button class="primary" data-confirm @click=${() => this._import(id)}>${t.confirm}</button>
        </div>
      </div>`;
    const counts = active?.response;
    return html`
      <button data-import ?disabled=${this._action?.status === "busy"}
        @click=${() => { this._action = {id, status:"confirm"}; }}>
        <ha-icon icon="mdi:database-import-outline"></ha-icon>
        ${active?.status === "busy" ? t.busy : t.import}
      </button>
      ${active?.status === "error" ? html`<p class="message" role="alert">${t.failed}</p>` : nothing}
      ${counts ? html`<p class="message" role="status">${METRICS.some(key => counts[key].imported)
        ? [t.imported, ...METRICS.map(key => t[key] + " " + counts[key].imported)].join(" · ")
        : t.unchanged}</p>` : nothing}
    `;
  }

  render() {
    if (!this.hass) return nothing;
    const locale = (this.hass.locale?.language || this.hass.language || "en").slice(0, 2);
    const t = usageLabels(locale);
    const today = new Intl.DateTimeFormat("sv-SE", {timeZone:this.hass.config?.time_zone})
      .format(new Date());
    const reports = [];
    for (const device of this.devices || []) {
      if (device.accountOnly) continue;
      const observed = visible(this.hass, device, "observed_cycles");
      const report = {device, day:[], month:[], cycles:observedCycles(observed?.attributes?.cycles)};
      for (const [period, suffix] of [["day","month"], ["month","year"]]) {
        for (const key of METRICS) {
          const state = visible(this.hass, device, key + "_" + suffix);
          if (state) report[period].push({key,state,slots:series(state.attributes, period, today)});
        }
      }
      if (report.day.length || report.month.length || report.cycles.total) reports.push(report);
    }
    if (!reports.length) return html`<p>${t.empty}</p>`;
    const choices = ["day","month"].filter(key => reports.some(report => report[key].length));
    const period = choices.includes(this._period) ? this._period : choices[0] || "day";
    const dates = new Intl.DateTimeFormat(locale, {
      timeZone:"UTC", month:"short", [period === "day" ? "day" : "year"]:"numeric",
    });
    const ctx = {locale, t, period, number:new Intl.NumberFormat(locale),
      date:key => dates.format(dateAt(key))};
    return html`
      <div class="toolbar">
        ${choices.length > 1 ? html`
          <div class="periods" role="group" aria-label=${t.period}>
            ${choices.map(key => html`<button data-period=${key} aria-pressed=${String(period === key)}
              @click=${() => { this._period = key; }}>${t[key]}</button>`)}
          </div>` : nothing}
        ${choices.length ? html`<p>${t.full}</p>` : nothing}
      </div>
      ${reports.filter(report => report[period].length || report.cycles.total).map(report => html`
        <article class="surface">
          <header class="section">
            <h2>${report.device.name}</h2>
            ${this._importControls(report, ctx)}
          </header>
          ${report[period].length ? html`
            <div class="section metrics">${report[period].map(metric => this._metric(metric,ctx))}</div>
          ` : nothing}
          ${this._cycles(report,ctx)}
        </article>`)}
    `;
  }
}

define("holabrain-usage", HolabrainUsage);
