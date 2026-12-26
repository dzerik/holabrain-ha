/**
 * <holabrain-dishwasher-card> — the full view of one dishwasher.
 *
 * Programme controls precede supplies. Wider cards place these groups side by
 * side and narrow Lovelace cards stack them. All commands go through HA.
 *
 * Sections whose entities are absent (a model without salt sensing, statistics
 * entities left disabled) are simply skipped, so the same card serves every
 * dishwasher model without configuration.
 *
 * Property: `deviceId` — device registry id; empty renders the first device.
 */

import { css, html, nothing, define } from "../lit-base.js";
import { controls, surfaces } from "../styles.js";
import { mobileBase } from "../mobile-css.js";
import { HolabrainDeviceBase } from "./holabrain-device-base.js";
import { renderEntityRow } from "./holabrain-controls.js";
import { formatMinutes } from "../i18n.js";
import { remainingEntities } from "../ha-registry.js";
import { choices, extraPicker, finishTime, plannerStyles, programmePicker } from "./dishwasher-planner.js";
import { scheduleControl, scheduleStyles } from "./dishwasher-schedule.js";
import "./holabrain-controls.js";
import "./holabrain-metric.js";
import "./holabrain-stage-bar.js";

/** Stage order of a wash cycle; `idle` is not a stage the user waits through. */
const STAGE_ORDER = ["pre_wash", "main_wash", "rinse", "drying", "finished"];

/** Roles the dedicated sections already render — everything else is "other". */
const HANDLED_ROLES = [
  "power",
  "running",
  "start_cycle",
  "auto_door_open",
  "wash_stage",
  "program",
  "program_select",
  "wash_zone",
  "extra_option",
  "fault",
  "remaining_time",
  "temperature",
  "door",
  "salt_low",
  "rinse_aid_low",
  "rinse_aid_level",
  "water_softener",
  "salt_refills",
  "rinse_aid_refills",
  "energy_month",
  "energy_year",
  "water_month",
  "water_year",
];

const STATUS_TONE = {
  fault: "bad",
  offline: "bad",
  running: "ok",
  finished: "ok",
  paused: "warn",
};

class HolabrainDishwasherCard extends HolabrainDeviceBase {
  static get properties() {
    return {
      ...super.properties,
      _pendingAction: { type: String, state: true },
      _schedule: { state: true },
    };
  }

  constructor() {
    super();
    this._pendingAction = "";
  }

  willUpdate(changed) {
    super.willUpdate(changed);
    if (this._schedule && (
      this._schedule.id !== this.entityIdFor("program_select") ||
      !this.attrOf("program_select", "delay_supported") ||
      this._status !== (this._schedule.cancel ? "delay" : "standby")
    )) this._schedule = null;
  }

  connectedCallback() {
    super.connectedCallback();
    // The projected end advances with the clock even if HA has no new states.
    this._minuteTimer = setInterval(() => this.requestUpdate(), 60000);
  }

  disconnectedCallback() {
    clearInterval(this._minuteTimer);
    super.disconnectedCallback();
  }

  static get styles() {
    return [
      surfaces,
      controls,
      plannerStyles,
      scheduleStyles,
      css`
        :host { display: block; min-width: 0; container: dishwasher / inline-size; }
        .surface { overflow: hidden; color: var(--primary-text-color); }
        .overview { display: flex; gap: 20px; align-items: center; padding: 26px 28px;
          background: linear-gradient(110deg, color-mix(in srgb, var(--hb-accent) 7%, transparent),
            transparent 58%); }
        .hero { display: flex; gap: 22px; align-items: center; flex: 1 1 auto; min-width: 0; }
        .machine { width: 82px; height: auto; flex: none; color: var(--hb-accent); }
        .hero-main { min-width: 0; }
        .identity, .subline, .badges, .actions, .status, .hero-reading, .model-line,
        .section-title, .readout { display: flex; gap: 10px; align-items: center; }
        .identity, .subline, .actions, .readout, .badges { flex-wrap: wrap; }
        .identity { gap: 2px 14px; }
        .device-name { margin: 0; font-size: 21px; font-weight: 600; line-height: 1.25;
          letter-spacing: -.3px; overflow-wrap: anywhere; }
        .model-line { color: var(--hb-muted); font: 12px ui-monospace, monospace; gap: 2px; }
        .status { font-size: 16px; font-weight: 500; gap: 8px; }
        .state-dot { width: 8px; height: 8px; flex: none; border-radius: 50%;
          background: var(--hb-muted); }
        .ok .state-dot, .bad .state-dot, .warn .state-dot { background: currentColor; }
        .readout { gap: 10px 16px; margin-top: 10px; }
        .badges { gap: 6px; }
        .subline { font-size: 14px; margin-top: 6px; }
        .hero-reading { gap: 2px; }
        .hero-side { margin-left: auto; text-align: right; }
        .stage { padding: 2px 28px 24px; }
        .actions { flex-shrink: 0; margin-left: auto; }
        .actions button { min-width: 108px; min-height: 44px; font-size: 14px; }
        .actions button:disabled { background: transparent; border-color: var(--divider-color);
          color: var(--primary-text-color); opacity: .48; }
        .actions ha-icon, .section-title ha-icon { --mdc-icon-size: 19px; }
        .sections { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 425px), 1fr)); }
        .sections > .section, .usage, details { border-top: 1px solid var(--divider-color, #ddd); }
        .section { padding: 22px 28px; min-width: 0; }
        .section-title { margin-bottom: 12px; font-size: 16px; color: var(--primary-text-color);
          letter-spacing: -.1px; }
        .section-title ha-icon { color: var(--hb-accent); }
        .metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
        .usage .metrics { grid-template-columns: repeat(auto-fit, minmax(min(100%, 190px), 1fr)); }
        .usage .section-title { margin-bottom: 18px; }
        .settings { --hb-select-width: 48%; }
        @container dishwasher (min-width: 850px) {
          .sections > .section + .section { border-left: 1px solid var(--divider-color, #ddd); }
        }
        @container dishwasher (max-width: 849px) {
          .overview { flex-wrap: wrap; gap: 16px; padding: 20px; }
          .hero { flex-basis: 100%; gap: 15px; }
          .machine { width: 64px; }
          .device-name { font-size: 19px; }
          .section { padding: 18px 20px; }
          .actions { margin: 0; width: 100%; }
          .actions button { flex: 1 1 96px; }
        }
        @container dishwasher (max-width: 540px) {
          .overview { padding: 16px; gap: 12px; }
          .hero { display: grid; grid-template-columns: 46px minmax(0,1fr); gap: 12px; }
          .hero-main { display: contents; }
          .hero-side, .readout, .subline { grid-column: 1 / -1; margin: 0; text-align: left; }
          .machine { width: 46px; }
          .section { padding: 16px; }
          .stage { padding: 0 16px 16px; }
          .device-name { font-size: 17px; }
          .readout { gap: 8px; }
          .status { font-size: 15px; }
          .usage .metrics { grid-template-columns: repeat(2, minmax(0,1fr)); gap: 16px 8px; }
        }
        details { padding: 0; }
        details > summary { cursor: pointer; min-height: 48px; display: flex; align-items: center;
          padding: 12px 20px; color: var(--hb-muted); font-size: 13px; font-weight: 500;
          list-style-position: inside; }
        details > summary::after { content: "+"; margin-left: auto; font-size: 20px; }
        details[open] > summary::after { content: "−"; }
        details[open] > .detail-body { animation: hb-detail-in 160ms ease-out; }
        .detail-body { padding: 0 20px 16px; }
        @keyframes hb-detail-in { from { opacity: 0; transform: translateY(-3px); } to { opacity: 1; transform: none; } }
        @media (prefers-reduced-motion: reduce) { .detail-body { animation: none !important; } }
      `,
      mobileBase,
    ];
  }

  // ── derived appliance status ────────────────────────────────────────────
  /**
   * Collapse power / fault / stage / running into the single status the user
   * cares about, the way the appliance's own display does.
   */
  get _status() {
    if (!this.isAvailable()) return "offline";
    const power = this.stateOf("power");
    if (power !== null && power !== "on") return "off";
    const fault = this.stateOf("fault");
    if (fault !== null && fault !== "none") return "fault";
    if (this.attrOf("program_select", "delay_active")) return "delay";
    const stage = this.stateOf("wash_stage");
    if (stage === "finished") return "finished";
    if (this.isOn("running")) return "running";
    // The running switch is unknown outside a cycle and off when paused.
    if (this.stateOf("running") === "off" || (stage !== null && stage !== "idle")) return "paused";
    return "standby";
  }

  get _stages() {
    const options = this.attrOf("wash_stage", "options");
    let ids = (
      Array.isArray(options)
        ? options.filter((id) => id !== "idle")
        : STAGE_ORDER
    ).slice();
    ids.sort((a, b) => {
      const ai = STAGE_ORDER.indexOf(a);
      const bi = STAGE_ORDER.indexOf(b);
      return (ai < 0 ? STAGE_ORDER.length : ai) - (bi < 0 ? STAGE_ORDER.length : bi);
    });
    const plan = this.attrOf("program_select", "reported_cycle_stages");
    if (Array.isArray(plan) && plan.includes(this.stateOf("wash_stage")) &&
        plan.every(id => ids.includes(id)) && new Set(plan).size === plan.length) {
      ids = ids.includes("finished") ? [...plan, "finished"] : plan;
    }
    return ids.map((id) => ({
      id,
      // Home Assistant translates the enum options for us.
      label: this.displayOf("wash_stage", this.device, id),
    }));
  }

  // ── sections ────────────────────────────────────────────────────────────
  _renderHero(device, t) {
    const status = this._status;
    const minutes = this.numberOf("remaining_time");
    const running = status === "running" || status === "paused";
    const programRole = status === "standby" && this.stateOf("program_select") !== null
      ? "program_select" : "program";
    const program = this.stateOf(programRole) !== null ? this.displayOf(programRole) : null;
    const temperature = this.stateOf("temperature") !== null
      ? this.displayOf("temperature")
      : null;
    return html`
      <div class="hero">
        <svg class="machine" aria-hidden="true" viewBox="0 0 84 94" fill="none"
          stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">
          <rect x="7" y="4" width="70" height="82" rx="6" fill="currentColor" fill-opacity=".08"/>
          <path d="M7 22h70M14 86v4h8v-4m40 0v4h8v-4M16 13h8m34 0h9"/>
          <path d="M32 13h1m6 0h1" stroke-width="3.5"/>
          <rect x="15" y="30" width="54" height="48" rx="3" fill="var(--card-background-color,#fff)"/>
          <path d="M21 57v12h42V57M21 62h42M29 63v6m9-6v6m9-6v6m9-6v6"/>
          <path d="M27 62a12 12 0 1 1 18 0m-13-3a7 7 0 1 1 9-1m11 4 2-17h8l-1 17M23 35l-1 4m30-4-1 4m-13-4-1 4"/>
        </svg>
        <div class="hero-main">
          <div class="identity">
            <h2 class="device-name">${device.name}</h2>
            ${device.model ? html`<div class="model-line"><span>${device.model}</span>
              <holabrain-copy-button .value=${device.model} .hass=${this.hass}></holabrain-copy-button>
            </div>` : nothing}
          </div>
          <div class="readout">
            <div class="status ${STATUS_TONE[status] || ""}">
              <span class="state-dot" aria-hidden="true"></span>${t(`state_${status}`)}
            </div>
            ${this._renderBadges(t)}
          </div>
          ${program || (running && temperature) ? html`<div class="subline">
            ${program ? html`<span class="hero-reading">${program}
              <holabrain-copy-button .value=${this.stateOf(programRole)} .hass=${this.hass}
                .label=${`${t("copy")} ${this.labelOf(programRole)}`}></holabrain-copy-button>
            </span>` : nothing}
            ${running && temperature ? html`<span class="hero-reading">${temperature}
              <holabrain-copy-button .value=${this.stateOf("temperature")} .hass=${this.hass}
                .label=${`${t("copy")} ${this.labelOf("temperature")}`}></holabrain-copy-button>
            </span>` : nothing}
          </div>` : nothing}
        </div>
        ${running && minutes !== null
          ? html`<div class="hero-side">
              <holabrain-metric
                large
                .label=${t("time_remaining")}
                .value=${formatMinutes(minutes, t)}
                .copyValue=${this.stateOf("remaining_time") ?? undefined} .hass=${this.hass}
              ></holabrain-metric>
              ${status === "running" ? finishTime(this, minutes, true) : nothing}
            </div>`
          : nothing}
      </div>
    `;
  }

  _renderBadges(t) {
    const badges = [];
    if (this.stateOf("door") !== null) {
      const open = this.isOn("door");
      badges.push({
        label: open ? t("door_open") : t("door_closed"),
        icon: open ? "mdi:door-open" : "mdi:door-closed",
        tone: open ? "warn" : "",
      });
    }
    if (this.isOn("salt_low")) {
      badges.push({
        label: this.labelOf("salt_low"),
        icon: "mdi:shaker-outline",
        tone: "warn",
      });
    }
    if (this.isOn("rinse_aid_low")) {
      badges.push({
        label: this.labelOf("rinse_aid_low"),
        icon: "mdi:cup-water",
        tone: "warn",
      });
    }
    if (!badges.length) return nothing;
    return html`
      <div class="badges">
        ${badges.map(
          (badge) => html`<holabrain-badge
            .label=${badge.label}
            .icon=${badge.icon}
            .tone=${badge.tone}
          ></holabrain-badge>`
        )}
      </div>
    `;
  }

  _renderFault(t) {
    const fault = this.stateOf("fault");
    if (fault === null || fault === "none") return nothing;
    return html`
      <div class="banner bad">
        <ha-icon icon="mdi:alert"></ha-icon>
        <span>${t("state_fault")}: ${this.displayOf("fault")}</span>
      </div>
    `;
  }

  _renderStage() {
    const status = this._status;
    if (status !== "running" && status !== "paused") return nothing;
    const stages = this._stages;
    if (!stages.length) return nothing;
    return html`
      <div class="stage">
        <holabrain-stage-bar
          .stages=${stages}
          .current=${this.stateOf("wash_stage") || ""}
          ?paused=${status === "paused"}
        ></holabrain-stage-bar>
      </div>
    `;
  }

  _renderActions(t) {
    const status = this._status;
    const running = status === "running";
    const paused = status === "paused";
    const cycleRole = running || paused ? "running" : "start_cycle";
    const cycle = status === "delay" ? null : this.stateObj(cycleRole);
    if (!this.hasRole("power") && !cycle) return nothing;
    const powered = this.isOn("power");
    const available = this.isAvailable();
    // A never-pressed button has state "unknown". Only the running switch needs an on/off value.
    const canAct = cycleRole === "start_cycle"
      ? status === "standby" && cycle?.state !== "unavailable" && !this._schedule
      : this.stateOf("running") !== null;
    return html`
      <div class="actions">
          ${this.hasRole("power")
            ? html`<button
                class=${powered ? "" : "primary"}
                data-role-action="power" aria-busy=${this._pendingAction === "power" ? "true" : "false"}
                ?disabled=${!available || this._serviceBusy}
                @click=${() => this._runAction("power")}
              >
                <ha-icon icon="mdi:power"></ha-icon>
                <span>${this._pendingAction === "power" ? t("sending") : powered ? t("power_off") : t("power_on")}</span>
              </button>`
            : nothing}
          ${cycle
            ? html`<button
                class=${running ? "" : "primary"}
                data-role-action=${cycleRole} aria-busy=${this._pendingAction === cycleRole ? "true" : "false"}
                ?disabled=${!powered || !canAct || this._serviceBusy}
                @click=${() => this._runAction(cycleRole)}
              >
                <ha-icon
                  icon=${running ? "mdi:pause" : "mdi:play"}
                ></ha-icon>
                <span>${this._pendingAction === cycleRole ? t("sending")
                  : running ? t("pause") : paused ? t("resume") : t("start")}</span>
              </button>`
            : nothing}
      </div>
    `;
  }

  async _runAction(role) {
    if (this._serviceBusy) return;
    this._pendingAction = role;
    try {
      if (role === "start_cycle") {
        await this.callService("button", "press", {entity_id: this.entityIdFor(role)});
      } else {
        await this.toggleRole(role);
      }
    } finally {
      this._pendingAction = "";
    }
  }

  _renderSettings(device, t, extra, planning) {
    const extras = planning ? choices(this, "extra_option") : [];
    const mode = this.stateOf("program_select");
    const base = this.attrOf("program_select", "cycle_previews")?.[mode]?.none;
    const rows = ["program_select", "wash_zone", "extra_option", "auto_door_open"]
      .filter(role => !(planning && role === "program_select") && !(extras.length && role === "extra_option"))
      .map(role => this.entityIdFor(role))
      .filter(id => id && device.visibleEntityIds.includes(id));
    rows.push(...extra);
    if (!rows.length && !extras.length) return nothing;
    return html`<section class="section settings">
      <h3 class="section-title"><ha-icon icon="mdi:tune-variant"></ha-icon>${t("cycle_settings")}</h3>
      ${extras.length ? extraPicker(this, extras) : nothing}
      ${rows.map(id => renderEntityRow(this.hass, id, device.name))}
      ${planning && base?.auto_open === false && this.isOn("auto_door_open")
        ? html`<p class="door-exclusion">${t("cycle_no_door")}</p>` : nothing}
    </section>`;
  }

  _renderConsumables(device, t) {
    const rows = ["rinse_aid_level", "water_softener", "salt_low", "rinse_aid_low"]
      .filter(role => this.hasRole(role));
    const metrics = ["rinse_aid_refills", "salt_refills"].filter(role => this.stateOf(role) !== null);
    if (!rows.length && !metrics.length) return nothing;
    return html`
      <div class="section">
        <h3 class="section-title"><ha-icon icon="mdi:water-outline"></ha-icon>${t("consumables")}</h3>
        ${rows.map(role => {
          const id = this.entityIdFor(role);
          if (!role.endsWith("_low")) return renderEntityRow(this.hass, id, device.name);
          const state = this.stateOf(role);
          const text = state === "on" ? t("supply_low") : state === "off" ? t("supply_ready") : "";
          return html`<holabrain-state-row .hass=${this.hass} .entityId=${id}
            .label=${t(role === "salt_low" ? "supply_salt" : "supply_rinse")}
            .stateLabel=${text}></holabrain-state-row>`;
        })}
        ${metrics.length
          ? html`<div class="metrics" style="margin-top:12px">
              ${metrics.map(
                (role) => html`<holabrain-metric
                  .label=${this.labelOf(role)}
                  .value=${this.displayOf(role)}
                  .copyValue=${this.stateOf(role) ?? undefined} .hass=${this.hass}
                ></holabrain-metric>`
              )}
            </div>`
          : nothing}
      </div>
    `;
  }

  _renderStatistics(t) {
    // The cloud's own aggregation: already in kWh and litres, and it survives re-pairing.
    const roles = [
      "energy_month",
      "water_month",
      "energy_year",
      "water_year",
                ].filter((role) => this.hasRole(role));
    if (!roles.length) return nothing;
    return html`
      <div class="section usage">
        <h3 class="section-title"><ha-icon icon="mdi:chart-bar"></ha-icon>${t("statistics")}</h3>
        <div class="metrics">
          ${roles.map(
            (role) => html`<holabrain-metric
              .label=${this.labelOf(role)}
              .value=${this.displayOf(role)}
              .copyValue=${this.stateOf(role) ?? undefined} .hass=${this.hass}
            ></holabrain-metric>`
          )}
        </div>
      </div>
    `;
  }

  render() {
    const device = this.device;
    if (!this.hass || !device) return nothing;
    const t = this.t;
    const others = remainingEntities(device, HANDLED_ROLES);
    const actionable = others.filter(id => ["select", "number", "button", "switch"].includes(id.split(".")[0]));
    const readings = others.filter(id => !actionable.includes(id));
    const modes = ["off", "standby", "finished"].includes(this._status)
      ? choices(this, "program_select") : [];
    return html`
      <div class="surface" @holabrain-toast=${this._onToast}>
        ${this._renderFault(t)}
        <div class="overview">${this._renderHero(device, t)}${this._renderActions(t)}</div>
        ${this._renderStage()}
        ${scheduleControl(this)}
        ${modes.length ? programmePicker(this, modes) : nothing}
        <div class="sections">
          ${this._renderSettings(device, t, actionable, modes.length > 0)}
          ${this._renderConsumables(device, t)}
        </div>
        ${this._renderStatistics(t)}
        ${readings.length || device.firmware ? html`<details class="section"><summary>${t("more_details")}</summary>
        <div class="detail-body">
          ${device.firmware ? html`<div class="firmware">${t("cycle_firmware")}
            <code>${device.firmware}</code>
            <holabrain-copy-button .value=${device.firmware} .hass=${this.hass}></holabrain-copy-button>
          </div>` : nothing}
          ${readings.map(entityId => renderEntityRow(this.hass, entityId, device.name))}
        </div>
      </details>` : nothing}
      </div>
    `;
  }
}

define("holabrain-dishwasher-card", HolabrainDishwasherCard);
