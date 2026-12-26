/** Maintenance uses the HA sensor and local log service only. */
import { LitElement, css, define, html, nothing } from "../lit-base.js";
import { controls, surfaces } from "../styles.js";
import { formatMinutes, translator } from "../i18n.js";
import { maintenanceLabels } from "./maintenance-i18n.js";

const supplies = ["salt", "rinse_aid"];
const count = n => Number.isInteger(n) && n >= 0;
const dated = value => typeof value === "string" && /^\d{4}-\d{2}-\d{2}(T|$)/.test(value)
  && Number.isFinite(Date.parse(value));
const readable = state => ["ok", "due", "unknown"].includes(state);
const row = (title, value) => html`<div><dt>${title}</dt><dd>${value}</dd></div>`;

class HolabrainMaintenance extends LitElement {
  static properties = {
    devices: {attribute: false},
    hass: {attribute: false},
    _intent: {state: true},
    _busy: {state: true},
    _feedback: {state: true},
  };

  static styles = [surfaces, controls, css`
    :host { display: grid; gap: 16px; color: var(--primary-text-color); font-size: 14px;
      line-height: 1.45; overflow-wrap: anywhere; container-type: inline-size; }
    h2, h3, p, dl, dd { margin: 0; }
    h2 { font-size: 19px; font-weight: 600; }
    h3 { font-size: 16px; font-weight: 600; }
    article { min-width: 0; }
    header, .line, .actions, dl > div, li {
      display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 14px;
      justify-content: space-between;
    }
    header { padding: 16px 20px; border-bottom: 1px solid var(--divider-color); }
    .state { display: flex; align-items: center; gap: 7px; font-weight: 500; }
    .state::before {
      content: ""; width: 9px; height: 9px; border-radius: 50%; background: var(--hb-muted);
    }
    .state[data-state=ok]::before { background: var(--hb-ok); }
    .state[data-state=due]::before { background: var(--hb-warn); }
    .body { display: grid; }
    .cleaning, .refill { min-width: 0; padding: 16px 20px; }
    .refills, .refill + .refill { border-top: 1px solid var(--divider-color); }
    .reading { font-variant-numeric: tabular-nums; }
    .line > span { font-weight: 500; }
    .notice { padding-inline: 5px; border-radius: 4px;
      background: color-mix(in srgb, var(--hb-warn) 18%, transparent); }
    .actions { justify-content: start; gap: 8px; margin-top: 12px; }
    button, summary { min-height: 44px; }
    dl { display: grid; gap: 6px; margin-top: 10px; }
    dt, small, summary, time, .empty { color: var(--hb-muted); }
    small, summary { font-size: 13px; }
    dd { font-weight: 500; font-variant-numeric: tabular-nums; }
    .cycles { margin-top: 12px; }
    progress {
      display: block; width: 100%; height: 7px; margin: 7px 0; appearance: none;
      border: none; background: var(--divider-color); border-radius: 4px; overflow: hidden;
      accent-color: var(--progress, var(--hb-accent));
    }
    progress::-webkit-progress-bar { background: var(--divider-color); }
    progress::-webkit-progress-value { background: var(--progress, var(--hb-accent)); }
    progress::-moz-progress-bar { background: var(--progress, var(--hb-accent)); }
    progress.due { --progress: var(--hb-warn); }
    .refill .actions { justify-content: space-between; align-items: center; margin-top: 8px; }
    details[open] { flex-basis: 100%; }
    summary { cursor: pointer; padding: 12px 0; }
    ol { list-style: none; margin: 0; padding: 0; max-height: 200px; overflow: auto; }
    li { font-size: 13px; padding: 6px 0; border-top: 1px solid var(--divider-color); }
    .empty { padding: 20px; }
    .feedback { border-inline-start: 4px solid var(--hb-ok); padding: 10px 16px;
      border-block-end: 1px solid var(--divider-color); }
    .feedback[role=alert] { border-inline-start-color: var(--hb-bad); }
    dialog { max-width: min(390px, calc(100vw - 28px)); width: 100%;
      border: none; padding: 20px; background: var(--card-background-color, #fff);
      border-radius: var(--hb-radius); color: inherit; }
    dialog::backdrop { background: rgb(0 0 0 / 48%); }
    dialog .actions { justify-content: end; margin-top: 20px; }
    dialog p, dialog label { margin-top: 12px; }
    label { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
    input { width: 90px; min-height: 44px; padding: 8px; background: transparent;
      color: inherit; font: inherit; font-size: 16px; border: 1px solid var(--hb-muted);
      border-radius: 6px; }
    @container (min-width: 750px) {
      .body.split { grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr); }
      .refills { border-top: none; border-inline-start: 1px solid var(--divider-color); }
      .body:not(.split) .cleaning {
        display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr); gap: 40px;
      }
    }
    @container (max-width: 480px) {
      header, .cleaning, .refill { padding: 14px; }
      button { flex: 1 1 auto; }
      .actions { gap: 6px; }
      .actions button { padding: 7px 10px; }
    }
  `];

  get _admin() { return this.hass?.user?.is_admin === true; }

  _action(device, action, label, title = label) {
    const ask = () => {
      const entity = device.roles.maintenance;
      const limit = this.hass.states[entity].attributes?.reminder_after;
      this._intent = {
        action, entity, id: device.id, name: device.name,
        interval: count(limit) ? String(limit) : "",
      };
      this._feedback = null;
    };
    return html`<button data-action=${action} ?disabled=${this._busy}
      aria-label=${title + " · " + device.name} @click=${ask}>${label}</button>`;
  }

  _canSave() {
    if (!this._admin || !this._intent || this._busy) return false;
    const {id, action, entity} = this._intent;
    const current = this.devices?.find(device => device.id === id);
    const sensor = this.hass.states?.[entity];
    return current?.roles?.maintenance === entity && readable(sensor?.state)
      && (!supplies.includes(action) || !!sensor.attributes?.refills?.[action]);
  }

  updated() {
    if (!this._intent) return;
    if (!this._canSave()) {
      this._cancel();
      return;
    }
    const dialog = this.shadowRoot.querySelector("dialog");
    if (!dialog.open) {
      dialog.showModal();
      dialog.querySelector("input, [data-cancel]").focus();
    }
  }

  _cancel() {
    this.shadowRoot.querySelector("dialog")?.close();
    this._intent = null;
  }

  async _save(event) {
    event.preventDefault();
    if (!this._canSave()) return;
    const {id, action} = this._intent;
    const payload = {device_id: id, action};
    if (action === "reminder") {
      const input = event.currentTarget.elements.cycles;
      if (!input.reportValidity()) return;
      payload.cycles = input.valueAsNumber;
    }
    this._cancel();
    this._busy = true;
    this._feedback = {id, key: "busy"};
    try {
      await this.hass.callService("holabrain", "record_maintenance", payload);
      this._feedback = {id, key: "saved"};
    } catch (error) {
      this._feedback = {id, key: "error", reason: error?.message};
    } finally {
      this._busy = false;
    }
  }

  _dialog(t) {
    const {action, name, interval} = this._intent;
    return html`<dialog aria-labelledby="question" aria-describedby="scope" @cancel=${this._cancel}>
      <form @submit=${this._save}>
        <h2 id="question">${t.confirm[action]}</h2>
        <p><strong>${name}</strong></p>
        ${action === "reminder" ? html`
          <label>${t.interval}
            <input name="cycles" type="number" min="0" max="999" step="1" required
              inputmode="numeric" .value=${interval} aria-describedby="range">
          </label>
          <small id="range">${t.range}</small>` : nothing}
        <p id="scope">${t.local}</p>
        <div class="actions">
          <button type="button" data-cancel @click=${this._cancel}>${t.cancel}</button>
          <button class="primary" type="submit" data-save>${t.save}</button>
        </div>
      </form>
    </dialog>`;
  }

  _time(value, clock = false) {
    const locale = this.hass.locale?.language || this.hass.language || "en";
    // Calendar dates carry no offset. Only instants should move into the HA time zone.
    const calendar = value.length === 10;
    const timeZone = calendar ? "UTC" : this.hass.config?.time_zone;
    const timeStyle = !calendar && clock ? "short" : undefined;
    this._formats ??= new Map();
    const key = [locale, timeZone, timeStyle].join("/");
    if (!this._formats.has(key)) {
      this._formats.set(key, new Intl.DateTimeFormat(locale, {
        timeZone, dateStyle: "medium", timeStyle,
      }));
    }
    const format = this._formats.get(key);
    return html`<time datetime=${value}>${format.format(Date.parse(value))}</time>`;
  }

  _cleaning(device, data, t) {
    const {filter_level:level, filter_unused:left, cycles_since_clean:cycles,
      reminder_after:limit, cycle_source:source, wash_minutes:minutes} = data;
    const validLevel = count(level) && level <= 2;
    const validLife = count(left) && left <= 100;
    const timeLabel = data.kind === "washer" && t.washerMinutes || t.minutes;
    const reminder = count(limit) && limit > 0;
    return html`<section class="cleaning">
      <div>
        <div class="line">
          <h3>${validLevel || validLife ? t.filter : t.clean}</h3>
          ${validLevel ? html`
            <span class=${level === 2 ? "notice" : ""}>${t.levels[level]}</span>` : nothing}
        </div>
        ${data.appliance_due && level !== 2 ? html`<p>${t.applianceDue}</p>` : nothing}
        <dl>
          ${validLife ? row(t.remaining, left + "%") : nothing}
          ${count(minutes)
            ? row(timeLabel, formatMinutes(minutes, translator(this.hass))) : nothing}
          ${dated(data.cleaned_at) ? row(t.cleanedAt, this._time(data.cleaned_at)) : nothing}
          ${limit === 0 ? row(t.reminder, t.off) : nothing}
          ${reminder && !count(cycles) ? row(t.interval, limit) : nothing}
        </dl>
      </div>
      <div>
        ${count(cycles) ? html`<div class="cycles">
          <div class="line">
            <span>${t.cycles}</span>
            <strong class="reading">${cycles}${reminder ? " / " + limit : ""}</strong>
          </div>
          ${reminder ? html`<progress aria-label=${t.cycles} max=${limit}
            value=${Math.min(cycles, limit)} class=${cycles >= limit ? "due" : ""}>
          </progress>` : nothing}
          ${["appliance","observed"].includes(source) ? html`<small>${t[source]}</small>` : nothing}
        </div>` : nothing}
        ${this._admin ? html`<div class="actions">
          ${this._action(device, "cleaned", t.cleaned)}
          ${this._action(device, "reminder", t.reminder)}
        </div>` : nothing}
      </div>
    </section>`;
  }

  _refill(device, kind, value, t) {
    const events = (Array.isArray(value.events) ? value.events : [])
      .filter(event => dated(event?.at) && count(event.quantity) && event.quantity > 0 &&
        ["counter","observed","manual"].includes(event.source))
      .sort((a,b) => Date.parse(b.at) - Date.parse(a.at));
    return html`<section class="refill">
      <div class="line">
        <h3>${t[kind]}</h3>
        ${typeof value.low === "boolean" ? html`<span class=${value.low ? "notice" : ""}>
          ${value.low ? t.low : t.enough}</span>` : nothing}
      </div>
      <dl>
        ${count(value.count) ? row(t.count, value.count) : nothing}
        ${dated(value.next_estimate) ? row(t.estimate,
          html`<span data-estimate>${this._time(value.next_estimate)}</span>`) : nothing}
      </dl>
      <div class="actions">
        ${events.length ? html`<details>
          <summary aria-label=${t.history + " · " + t[kind]}>
            ${t.history} (${events.length})
          </summary>
          <ol>${events.map(event => html`<li>${this._time(event.at, true)}
            <span>${t[event.source]}${event.quantity > 1 ? " × " + event.quantity : ""}</span>
          </li>`)}</ol>
        </details>` : nothing}
        ${this._admin ? this._action(device, kind, t.refill, t.refill + " · " + t[kind]) : nothing}
      </div>
    </section>`;
  }

  _device(device, t) {
    const sensor = this.hass?.states?.[device.roles.maintenance];
    const state = readable(sensor?.state) ? sensor.state : "unavailable";
    const data = sensor?.attributes || {};
    const refills = supplies.filter(key => data.refills?.[key]);
    return html`<article class="surface">
      <header>
        <h2>${device.name}</h2><span class="state" data-state=${state}>${t[state]}</span>
      </header>
      ${this._admin && this._feedback?.id === device.id ? html`
        <p class="feedback" role=${this._feedback.key === "error" ? "alert" : "status"}>
          ${t[this._feedback.key]} ${this._feedback.reason || ""}
        </p>` : nothing}
      ${state === "unavailable" ? nothing : html`<div class="body ${refills.length ? "split" : ""}">
        ${this._cleaning(device, data, t)}
        ${refills.length ? html`<div class="refills">
          ${refills.map(key => this._refill(device, key, data.refills[key], t))}
        </div>` : nothing}
      </div>`}
    </article>`;
  }

  render() {
    const t = maintenanceLabels(this.hass);
    const devices = (this.devices || []).filter(device =>
      device.roles?.maintenance?.startsWith("sensor."));
    return html`
      ${devices.length ? devices.map(device => this._device(device, t))
        : html`<p class="empty">${t.empty}</p>`}
      ${this._intent ? this._dialog(t) : nothing}
    `;
  }
}
define("holabrain-maintenance", HolabrainMaintenance);
