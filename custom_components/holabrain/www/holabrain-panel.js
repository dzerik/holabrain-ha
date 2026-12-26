/**
 * HolaBrain — sidebar panel.
 *
 * A thin host around the shared components: it renders one
 * `<holabrain-device-card>` per appliance plus a diagnostics tab listing every
 * entity of the integration. All the data plumbing lives in
 * `HolabrainDeviceBase`, which the Lovelace card reuses unchanged.
 *
 * The panel reads `hass.states` and calls services — it never contacts the
 * cloud API, so it is a pure Home Assistant client and works offline exactly as
 * well as the rest of the dashboard.
 */

import { css, html, nothing, define } from "./lit-base.js";
import { controls, surfaces } from "./styles.js";
import { mobileBase } from "./mobile-css.js";
import { HolabrainDeviceBase } from "./components/holabrain-device-base.js";
import { entityLabel, formatState } from "./ha-registry.js";
import "./components/holabrain-device-card.js";
import "./components/holabrain-usage.js";
import "./components/holabrain-maintenance.js";
import "./components/holabrain-toast.js";
import "./components/holabrain-copy-button.js";
import "./holabrain-debug-panel.js";

/** Integration version, injected as `?v=` by the panel registration. */
const VERSION = new URL(import.meta.url).searchParams.get("v") || "";

class HolabrainPanel extends HolabrainDeviceBase {
  static get properties() {
    return {
      ...super.properties,
      narrow: { type: Boolean },
      panel: { type: Object },
      _tab: { type: Number, state: true },
      _filter: { type: String, state: true },
      _askScan: { type: Boolean, state: true },
      _scanning: { type: Boolean, state: true },
      _entitySearch: { type: String, state: true },
      _entityDevice: { type: String, state: true },
      _diagnosticEntry: { type: String, state: true },
    };
  }

  constructor() {
    super();
    this.narrow = false;
    this._tab = 0;
    this._filter = "";
    this._askScan = false;
    this._scanning = false;
    this._entitySearch = "";
    this._entityDevice = "";
    this._diagnosticEntry = "";
  }

  updated(changed) {
    if (changed.has("_askScan")) {
      if (this._askScan) {
        const dialog = this.shadowRoot?.querySelector("dialog");
        if (dialog && !dialog.open) dialog.showModal();
        dialog?.querySelector("[data-cancel-scan]")?.focus();
      } else if (changed.get("_askScan")) {
        this.shadowRoot?.querySelector("[data-scan]")?.focus();
      }
    }
    if (changed.has("_tab") && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      this.shadowRoot?.querySelector(".content")?.animate(
        [{ opacity: 0.6, transform: "translateY(3px)" }, { opacity: 1, transform: "none" }],
        { duration: 160, easing: "ease-out" },
      );
    }
  }

  _onTabKey(event) {
    const tabs = [...this.shadowRoot.querySelectorAll('[role="tab"]')];
    const current = tabs.indexOf(event.currentTarget);
    let target;
    if (event.key === "ArrowRight") target = (current + 1) % tabs.length;
    if (event.key === "ArrowLeft") target = (current + tabs.length - 1) % tabs.length;
    if (event.key === "Home") target = 0;
    if (event.key === "End") target = tabs.length - 1;
    if (target === undefined) return;
    event.preventDefault();
    tabs[target].focus();
  }

  _closeScan(event) {
    event?.preventDefault();
    this.shadowRoot?.querySelector("dialog")?.close();
    this._askScan = false;
  }

  static get styles() {
    return [surfaces, controls, css`
      :host { display: block; min-height: 100%; box-sizing: border-box;
        font-family: var(--paper-font-body1_-_font-family, "Roboto", sans-serif);
        color: var(--primary-text-color); background: var(--primary-background-color); }
      * { box-sizing: border-box; }
      .shell { max-width: 1240px; margin: 0 auto; }
      .top { padding: 24px 24px 0; }
      .header, .brand, .account-tools, .account, .mode {
        display: flex; align-items: center; gap: 12px; min-width: 0;
      }
      .header { margin-bottom: 12px; justify-content: space-between; flex-wrap: wrap; }
      .brand { gap: 9px; }
      h1 { font-size: 24px; font-weight: 650; letter-spacing: -.6px; margin: 0; }
      .version { color: var(--hb-muted); font: 12px ui-monospace, monospace; }
      .account-tools { flex-wrap: wrap; gap: 6px 16px; margin-left: auto; }
      .account { flex-wrap: wrap; gap: 8px 18px; }
      .account-name { font-size: 13px; overflow-wrap: anywhere; }
      .mode { background: none; border: 0; padding: 6px 0; font-weight: 400; gap: 9px; }
      .mode-track { display: flex; align-items: center; flex: none; padding: 3px; width: 36px;
        height: 22px; border-radius: 12px; background: var(--hb-muted); }
      .mode-track::after { content: ""; height: 16px; width: 16px; background: white;
        border-radius: 50%; transition: transform 160ms ease-out; }
      .mode[aria-checked=true] .mode-track { background: var(--hb-accent); }
      .mode[aria-checked=true] .mode-track::after { transform: translateX(14px); }
      .header ha-icon, .tab ha-icon { --mdc-icon-size: 18px; }
      .header button { font-size: 13px; min-height: 38px; }
      .scan-btn { flex: none; }
      .tabs { display: flex; gap: 24px; border-bottom: 1px solid var(--divider-color, #dce1e6);
        overflow-x: auto; scrollbar-width: thin; }
      .tab { flex: 0 0 auto; min-height: 48px; margin: 0; padding: 10px 2px;
        border: 0; border-bottom: 3px solid transparent; border-radius: 0; background: none;
        color: var(--hb-muted); font-size: 14px; font-weight: 500; white-space: nowrap; }
      .tab.active { color: var(--hb-accent); border-bottom-color: var(--hb-accent); }
      .content { padding: 20px 24px 32px; min-width: 0; }
      .chips { margin-bottom: 20px; }
      .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 490px), 1fr));
        gap: 20px; align-items: start; }
      .grid > * { min-width: 0; }
      .empty, .notice { padding: 32px 24px; text-align: center; color: var(--hb-muted); }
      .empty p, .notice p { margin: 0 0 12px; line-height: 1.5; }
      .toolbar { display: flex; flex-wrap: wrap; align-items: end; gap: 16px; margin-bottom: 20px; }
      .toolbar label { display: grid; gap: 7px; color: var(--hb-muted); font-size: 13px; }
      .toolbar .search-field { flex: 1 1 240px; }
      .toolbar input, .toolbar select { width: 100%; min-height: 42px; font: inherit;
        color: var(--primary-text-color); background: var(--card-background-color, white);
        border: 1px solid var(--divider-color, #dce1e6); border-radius: 8px; padding: 9px 12px; }
      .toolbar select { min-width: 0; max-width: 100%; }
      .toolbar label:not(.search-field) { flex: 0 1 320px; min-width: 0; }
      table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 14px; }
      th { text-align: left; color: var(--hb-muted); font-size: 12px; font-weight: 500;
        background: var(--secondary-background-color, #f8f9fa); }
      th, td { padding: 12px 16px; border-bottom: 1px solid var(--divider-color, #dce1e6);
        vertical-align: middle; overflow-wrap: anywhere; }
      tbody tr:last-child td { border-bottom: 0; }
      tbody tr:hover { background: var(--secondary-background-color, #f8f9fa); }
      .device-column { width: 25%; }
      .state-column { width: 24%; }
      .entity-link { border: 0; background: transparent; padding: 0; min-height: 28px;
        color: var(--primary-text-color); font-size: 14px; font-weight: 500; text-align: left;
        justify-content: flex-start; }
      .entity-link:hover { color: var(--hb-accent); text-decoration: underline; background: none; }
      .technical-id, .state-value { display: flex; align-items: center; gap: 6px; min-width: 0; }
      .technical-id code { min-width: 0; overflow-wrap: anywhere; color: var(--hb-muted);
        font-family: ui-monospace, SFMono-Regular, monospace; font-size: 11px; }
      .state-value > span { min-width: 0; overflow-wrap: anywhere; }
      .state-value holabrain-copy-button { margin-left: auto; }
      .mobile-device { display: none; }
      .scroll { overflow: hidden; }
      .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
      .confirm { width: min(460px, calc(100vw - 32px)); max-height: calc(100dvh - 40px);
        overflow: auto; border: 1px solid var(--divider-color, #dce1e6); border-radius: 16px;
        padding: 24px; color: var(--primary-text-color); background: var(--card-background-color, white);
        box-shadow: 0 12px 48px rgb(0 0 0 / 20%); }
      .confirm[open] { animation: hb-dialog-in 160ms ease-out; }
      .confirm::backdrop { background: rgb(0 0 0 / 40%); }
      .confirm h2 { margin: 0 0 12px; font-size: 20px; font-weight: 600; }
      .confirm p { margin: 0 0 24px; color: var(--hb-muted); line-height: 1.6; }
      .confirm .actions { display: flex; gap: 12px; justify-content: flex-end; flex-wrap: wrap; }
      @keyframes hb-dialog-in { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
      @media (max-width: 768px) {
        .top { padding: 20px 16px 0; }
        .content { padding: 16px; }
        .header { gap: 6px 12px; margin-bottom: 8px; }
        .brand { order: 0; }
        .account-tools { order: 2; flex: 1 0 100%; }
        .account { flex: 1 1 100%; justify-content: space-between; }
        .header button { min-height: 44px; }
        .scan-btn, .refresh-btn { border: 0; background: none; padding: 4px; }
        .header .mode { font-size: 13px; }
        h1 { font-size: 22px; }
        .tabs { gap: 20px; }
        .grid { grid-template-columns: 1fr; gap: 16px; }
        .toolbar { gap: 12px; }
        .toolbar label, .toolbar label:not(.search-field) { width: 100%; flex-basis: 100%; }
      }
      @media (max-width: 560px) {
        .header { flex-wrap: wrap; }
        .header .scan-btn { font-size: 12px; }
        .account-name { flex-basis: 100%; }
        .account { gap: 4px; }
        .header .mode, .header .refresh-btn { font-size: 12px; }
        .brand { gap: 6px; }
        .device-column { display: none; }
        .mobile-device { display: block; margin-top: 2px; color: var(--hb-muted); font-size: 11px; }
        .state-column { width: 31%; }
        th, td { padding: 10px 12px; }
        .technical-id { gap: 2px; }
        .state-value { flex-wrap: wrap; gap: 2px; }
      }
      @media (prefers-reduced-motion: reduce) { *, *::before, *::after { animation: none !important; transition: none !important; } }
    `, mobileBase];
  }

  _onDevicesChanged(devices) {
    if (this._filter && !devices.some((device) => !device.accountOnly && device.id === this._filter)) {
      this._filter = "";
    }
    if (this._entityDevice && !devices.some((device) => device.id === this._entityDevice)) {
      this._entityDevice = "";
    }
  }

  get _appliances() {
    return this.devices.filter(device => !device.accountOnly);
  }

  get _visibleDevices() {
    return this._appliances.filter(device => !this._filter || device.id === this._filter);
  }

  _accountTools() {
    const accounts = this.devices.filter(device => device.accountOnly);
    if (!accounts.length) return nothing;
    const t = this.t;
    return html`<div class="account-tools">
      ${accounts.map(account => {
        const mode = this.stateOf("exclusive_mode", account);
        const refresh = this.stateObj("refresh_now", account);
        const extra = account.visibleEntityIds.filter(id => id !== account.roles.refresh_now && id !== account.roles.exclusive_mode);
        return html`<div class="account" role="group" aria-label=${account.name}>
          ${accounts.length > 1 ? html`<span class="account-name">${account.name}</span>` : nothing}
          ${extra.map(id => html`<button @click=${() => this.moreInfo(id)}>
            ${entityLabel(this.hass, id, account.name)}</button>`)}
          ${account.roles.exclusive_mode ? html`
            <button type="button" class="mode" role="switch" aria-checked=${String(mode === "on")}
              title=${t("mode_hint")} ?disabled=${!["on","off"].includes(mode) || this._serviceBusy}
              @click=${() => this.toggleRole("exclusive_mode", account)}>
              ${t("exclusive_label")}<span class="mode-track" aria-hidden="true"></span>
            </button>` : nothing}
          ${refresh ? html`
            <button type="button" class="refresh-btn" data-refresh
              ?disabled=${this._serviceBusy || refresh.state === "unavailable"}
              @click=${() => this.callService("button","press",{entity_id: account.roles.refresh_now})}>
              <ha-icon icon="mdi:refresh"></ha-icon>${t("refresh_label")}
            </button>` : nothing}
        </div>`;
      })}
    </div>`;
  }

  _renderChips() {
    const devices = this._appliances;
    if (devices.length < 2) return nothing;
    const t = this.t;
    return html`
      <div class="chips">
        <button
          class="chip ${this._filter ? "" : "active"}"
          aria-pressed=${this._filter ? "false" : "true"}
          @click=${() => (this._filter = "")}
        >
          ${t("devices")} · ${devices.length}
        </button>
        ${devices.map(
          (device) => html`<button
            class="chip ${this._filter === device.id ? "active" : ""}"
            aria-pressed=${String(this._filter === device.id)}
            @click=${() => (this._filter = device.id)}
          >
            ${device.name}
          </button>`
        )}
      </div>
    `;
  }

  _renderDevices() {
    const t = this.t;
    if (this.registryLoading) return this._renderRegistryState();
    if (this.registryError) return this._renderRegistryState();
    if (!this._appliances.length) {
      return html`<div class="empty">
        <p>${t("no_devices")}</p>
        <p class="muted">${t("no_devices_hint")}</p>
      </div>`;
    }
    return html`
      ${this._renderChips()}
      <div class="grid">
        ${this._visibleDevices.map(
          (device) => html`<holabrain-device-card
            .hass=${this.hass}
            .deviceId=${device.id}
          ></holabrain-device-card>`
        )}
      </div>
    `;
  }

  _renderEntities() {
    const t = this.t;
    if (this.registryLoading || this.registryError) return this._renderRegistryState();
    const rows = [];
    const scope = this.hass?.user?.is_admin && this._diagnosticEntry;
    const devices = this.devices.filter(device =>
      !scope || !device.configEntries.length || device.configEntries.includes(scope));
    const query = this._entitySearch.trim().toLocaleLowerCase();
    for (const device of devices) {
      if (this._entityDevice && device.id !== this._entityDevice) continue;
      for (const entityId of device.entityIds) {
        const name = entityLabel(this.hass, entityId, device.name);
        const value = formatState(this.hass, entityId);
        if (query && !`${device.name} ${name} ${entityId} ${value}`.toLocaleLowerCase().includes(query)) continue;
        rows.push({ device, entityId, name, value });
      }
    }
    if (!this.devices.length) {
      return html`<div class="empty">${t("no_devices")}</div>`;
    }
    return html`
      <div class="toolbar">
        <label class="search-field">${t("search_entities")}
          <input id="entity-search" type="search" .value=${this._entitySearch}
            @input=${event => (this._entitySearch = event.target.value)}>
        </label>
        <label>${t("devices")}
          <select .value=${this._entityDevice}
            @change=${event => (this._entityDevice = event.target.value)}>
            <option value="">${t("all_devices")}</option>
            ${devices.map(device => html`<option value=${device.id}>${device.name}</option>`)}
          </select>
        </label>
      </div>
      ${!rows.length ? html`<div class="empty surface" data-empty-results>
        <p>${t("no_results")}</p>
        <button data-clear-filters @click=${() => { this._entitySearch = ""; this._entityDevice = ""; }}>
          ${t("clear_filters")}
        </button>
      </div>` : html`
      <div class="surface scroll">
        <table>
          <caption class="sr-only">${t("diagnostics")}</caption>
          <thead>
            <tr>
              <th class="device-column" scope="col">${t("devices")}</th>
              <th scope="col">${t("entity_name")}</th>
              <th class="state-column" scope="col">${t("status")}</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(
              ({ device, entityId, name, value }) => html`
                <tr>
                  <td class="device-column">${device.name}</td>
                  <td>
                    <button class="entity-link" data-entity-link @click=${() => this.moreInfo(entityId)}>${name}</button>
                    <small class="mobile-device">${device.name}</small>
                    <div class="technical-id"><code>${entityId}</code>
                      <holabrain-copy-button .value=${entityId} .hass=${this.hass}></holabrain-copy-button>
                    </div>
                  </td>
                  <td><div class="state-value"><span>${value}</span>
                    <holabrain-copy-button .value=${this.hass?.states?.[entityId]?.state}
                      .hass=${this.hass}></holabrain-copy-button>
                  </div></td>
                </tr>
              `
            )}
          </tbody>
        </table>
      </div>
      `}
    `;
  }

  _renderRegistryState() {
    const t = this.t;
    return html`<div class="notice surface" role=${this.registryError ? "alert" : "status"}>
      <p>${t(this.registryError ? "registry_load_failed" : "loading_devices")}</p>
      ${this.registryError ? html`<button @click=${this.retryRegistry}>${t("retry")}</button>` : nothing}
    </div>`;
  }

  /**
   * Ask before scanning.
   *
   * Scanning needs the account session and the cloud allows only one, so it signs the
   * vendor's mobile app out. That is a real, visible consequence for the user, so it is
   * never done silently.
   */
  _renderScanConfirm() {
    const t = this.t;
    return html`<dialog
      class="confirm" aria-labelledby="scan-title" aria-describedby="scan-description"
      @cancel=${this._closeScan}
      @click=${(event) => {
        if (event.target !== event.currentTarget) return;
        const rect = event.currentTarget.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) this._closeScan(event);
      }}
    >
        <h2 id="scan-title">${t("scan")}</h2>
        <p id="scan-description">${t("scan_warning")}</p>
        <div class="actions">
          <button data-cancel-scan @click=${this._closeScan}>${t("scan_cancel")}</button>
          <button class="danger" data-confirm-scan @click=${this._scan}>${t("scan_confirm")}</button>
        </div>
    </dialog>`;
  }

  /** Show a toast directly, without an event round-trip. */
  _showToast(message, type = "info") {
    this.shadowRoot?.querySelector("holabrain-toast")?.show(message, type);
  }

  _scan = async () => {
    this._askScan = false;
    this._scanning = true;
    try {
      const succeeded = await this.callService("holabrain", "scan_devices", {});
      if (succeeded) this._showToast(this.t("scan_done"));
    } catch (err) {
      this._showToast(`${this.t("scan_failed")}: ${err?.message || err}`, "error");
    } finally {
      this._scanning = false;
    }
  };

  render() {
    const t = this.t;
    const admin = this.hass?.user?.is_admin === true;
    const tabs = [t("devices"), t("diagnostics")];
    const icons = ["mdi:devices", "mdi:pulse"];
    const visible = id => id && !this.hass.entities?.[id]?.hidden &&
      !this.hass.entities?.[id]?.hidden_by && this.hass.states?.[id];
    const reporting = this._appliances.filter(({roles}) => [roles.observed_cycles,
      roles.energy_month, roles.water_month, roles.energy_year, roles.water_year].some(visible));
    const usageTab = reporting.length ? tabs.push(t("statistics")) - 1 : -1;
    if (reporting.length) icons.push("mdi:chart-bar");
    const maintained = this._appliances.filter(({roles}) => visible(roles.maintenance));
    const serviceTab = maintained.length ? tabs.push(t("maintenance")) - 1 : -1;
    if (maintained.length) icons.push("mdi:wrench-outline");
    const activeTab = this._tab < tabs.length ? this._tab : 0;
    return html`
      <div class="shell"><div class="top">
        <div class="header">
          <div class="brand">
            <h1 id="panel-title">${t("panel_title")}</h1>
            ${VERSION ? html`<span class="version">v${VERSION}</span>` : nothing}
          </div>
          ${this._accountTools()}
          <button
            class="scan-btn" data-scan aria-haspopup="dialog"
            ?disabled=${this._scanning}
            @click=${() => (this._askScan = true)}
          >
            <ha-icon icon="mdi:magnify"></ha-icon>${this._scanning ? t("scanning") : t("scan")}
          </button>
        </div>
        <div class="tabs" role="tablist" aria-labelledby="panel-title">
          ${tabs.map(
            (label, index) => html`<button
              class="tab ${activeTab === index ? "active" : ""}"
              id=${`tab-${index}`} role="tab" aria-selected=${activeTab === index ? "true" : "false"}
              aria-controls="panel-content" tabindex=${activeTab === index ? "0" : "-1"}
              data-tab-index=${index}
              @click=${() => (this._tab = index)}
              @keydown=${this._onTabKey}
            >
              <ha-icon icon=${icons[index]}></ha-icon>${label}
            </button>`
          )}
        </div>
      </div>
      ${this._askScan ? this._renderScanConfirm() : nothing}
      <div class="content" id="panel-content" role="tabpanel" aria-labelledby=${`tab-${activeTab}`}
        @holabrain-toast=${this._onToast}>
        ${activeTab === 0 ? this._renderDevices()
          : activeTab === serviceTab ? html`<holabrain-maintenance .hass=${this.hass}
              .devices=${maintained}></holabrain-maintenance>`
          : activeTab === usageTab ? html`<holabrain-usage .hass=${this.hass}
              .devices=${reporting}></holabrain-usage>`
          : admin
          ? html`<holabrain-debug-panel .hass=${this.hass} @hb-account=${event => {
              if (this._diagnosticEntry !== event.detail) this._entityDevice = "";
              this._diagnosticEntry = event.detail;
            }}>${this._renderEntities()}</holabrain-debug-panel>`
          : this._renderEntities()}
      </div>
      <holabrain-toast></holabrain-toast>
      </div>
    `;
  }
}

define("holabrain-panel", HolabrainPanel);
