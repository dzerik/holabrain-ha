/** Read-only details for the selected, bound appliance. */
import { html, nothing } from "../lit-base.js";

const entries = obj => obj && typeof obj === "object" ? Object.entries(obj) : [];
const text = value => typeof value === "object" ? JSON.stringify(value) : String(value);
const label = (t, key) => {
  const name = "cmd_" + key;
  return t(name) === name ? key : t(name);
};

function washConfig(panel, result) {
  const {sn8Config: config, observed = {}, cloudMode = []} = result;
  const t = panel.t;
  const diy = Object.fromEntries(["diyWash","washTemp","rinseTemp","strength","waterLevel"]
    .filter(k => observed[k] != null).map(k => [k,observed[k]]));
  const measure = (value, unit) => value == null ? "—" : html`${text(value)} ${unit}`;
  const stage = value => {
    const key = "stage_" + (value === "run_drying" ? "drying" : value);
    return t(key) === key ? text(value) : t(key);
  };
  return html`<section id="wash-config" class="result">
    <div class="body-head"><h3>${t("inspect_cycles")}</h3>${panel._copy(result)}</div>
    <p class="help">${t("inspect_expected")}</p>
    <div class="meta">
      <span>${t("inspect_observed")} · ${measure(observed.realTemp, "°C")}</span>
      <span>modeEU · ${observed.modeEU ?? "—"}</span>
      <span>openType · ${config.openType ?? "—"}</span>
      ${cloudMode.length ? html`<span>cloudMode · ${cloudMode.join(", ")}</span>` : nothing}
    </div>
    ${["autoOpenDoorClose", "autoOpenDoor"].map(key => {
      const open = key === "autoOpenDoor";
      const stages = config[key + "Stage"] || {};
      const blocked = config[open ? "openNotSupportAddFunc" : "closeNotSupportAddFunc"] || {};
      const modes = entries(config[key]);
      if (!modes.length) return nothing;
      return html`<details ?open=${Number(config.openType) === (open ? 1 : 0) ||
          (Number(config.openType) !== (open ? 0 : 1) && open === (observed.autoDoorOpen === "1"))}>
        <summary>${t("cmd_autoDoorOpen")} · ${t(open ? "cmd_on" : "cmd_off")} · ${modes.length}</summary>
        ${modes.map(([mode, options])=>html`<div class="cycle">
          <strong>${label(t, mode)} ${panel._copy(options)}</strong>
          <div>
            ${entries(options).map(([extra, spec])=>{
              const steps = stages[mode+"-"+extra] ?? stages[mode];
              return html`<div class="cycle-line">
                <span>${extra === "default" ? t("inspect_base") : label(t,extra)}</span>
                <span>${Number(spec?.temp) > 0 ? measure(spec.temp, "°C") : "—"}</span>
                <span>${measure(spec?.time, t("inspect_min"))}</span>
              </div>
              ${steps && (extra === "default" || stages[mode+"-"+extra]) ?
                html`<small>${t("inspect_stages")} · ${Array.isArray(steps) ?
                  steps.map(stage).join(" → ") : text(steps)}</small>` : nothing}`;
            })}
            ${Array.isArray(blocked[mode]) && blocked[mode].length ?
              html`<small>${t("inspect_excluded")} · ${blocked[mode].map(k=>label(t,k)).join(", ")}</small>` : nothing}
          </div>
        </div>`)}
      </details>`;
    })}
    ${Object.keys(diy).length ? html`<details><summary>${t("inspect_diy")}</summary>
      <p class="help">${t("inspect_diy_help")}</p>${panel._values(diy)}</details>` : nothing}
    <details><summary>sn8Config · JSON</summary><pre>${JSON.stringify(result,null,2)}</pre></details>
  </section>`;
}

function firmware(panel, info) {
  const t = panel.t;
  const status = info.available === true ? "ota_available" :
    info.available === false ? "ota_none" : "ota_unknown";
  return html`<section class="result" id="ota-info" role="status">
    <div class="body-head"><h3>OTA · ${t(status)}</h3>${panel._copy(info)}</div>
    <div class="meta">
      <span>${t("ota_current")} · ${info.current || "—"}</span>
      ${info.latest ? html`<span>${t("ota_latest")} · ${info.latest}</span>` : nothing}
      ${info.component ? html`<span>${t("ota_component")} · ${info.component}</span>` : nothing}
    </div>
    ${info.description ? html`<p>${info.description}</p>` : nothing}
    ${info.status_error || info.release_error ? html`<p class="error">${t("ota_incomplete")}</p>` : nothing}
    <p class="help">${t("ota_help")}</p>
    <details><summary>JSON</summary><pre>${JSON.stringify(info,null,2)}</pre></details>
  </section>`;
}

export function applianceInspector(panel, device) {
  if (!device?.device_id) return nothing;
  const t = panel.t, busy = panel._busy.inspect;
  const read = action => {
    panel._details = {...panel._details, [action]:null};
    return panel._perform("debug_request", {device_id:device.device_id, action}, "inspect", data => {
      if (panel._profileRef === device.device_ref)
        panel._details = {...panel._details, [action]:data.response};
    });
  };
  const button = (action, icon) => html`<button id=${"read-"+action} ?disabled=${busy}
      @click=${()=>read(action)}><ha-icon icon=${icon}></ha-icon>${t("inspect_"+action)}</button>`;
  return html`<section class="result">
    <div class="profile-heading"><h3>${device.name} · ${device.model}</h3>
      ${device.device_type === "0xE1" ? button("wash_config","mdi:dishwasher") : nothing}
      ${button("ota","mdi:information-outline")}
    </div>
    ${panel._details?.ota ? firmware(panel,panel._details.ota) : nothing}
    ${panel._details?.wash_config ? washConfig(panel,panel._details.wash_config) : nothing}
  </section>`;
}
