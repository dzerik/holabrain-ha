/** Display the bound appliance's estimates. Only HA selects can offer choices. */
import { css, html, nothing } from "../lit-base.js";
import { formatMinutes } from "../i18n.js";
import { estimateSummary } from "./estimates.js";

const ICONS = {
  auto: "auto-fix", intensive: "pot-steam-outline", universal: "silverware-fork-knife",
  eco: "leaf", delicate: "glass-wine", "90mins": "timer-outline", rapid: "lightning-bolt",
  soak: "water-outline", party: "glass-cocktail", hygiene: "shield-check-outline",
  self_cleaning: "dishwasher",
};

export function choices(card, role) {
  const values = card.attrOf(role, "options");
  if (!card.device.visibleEntityIds.includes(card.entityIdFor(role)) || !Array.isArray(values)) return [];
  return values.filter(v => typeof v === "string" && v);
}

export function finishTime(card, minutes, live = false) {
  if (!Number.isFinite(minutes) || minutes <= 0) return nothing;
  const now = new Date();
  const reported = live && Date.parse(card.stateObj("remaining_time")?.last_updated);
  const end = new Date((reported || now.getTime()) + minutes * 60000);
  if (end <= now) return nothing;
  const {locale, config} = card.hass;
  const timeZone = locale?.time_zone === "server" ? config?.time_zone : undefined;
  const day = new Intl.DateTimeFormat("en", {timeZone, dateStyle:"short"});
  const tomorrow = day.format(now) !== day.format(end);
  const clock = new Intl.DateTimeFormat(locale?.language, {
    hour:"2-digit", minute:"2-digit", timeZone,
    hour12: locale?.time_format === "12" ? true : locale?.time_format === "24" ? false : undefined,
  });
  return html`<span class="finish">${card.t(live ? "cycle_end" : "cycle_finish")}
    <time datetime=${end.toISOString()}>${tomorrow ? card.t("cycle_tomorrow") + " " : ""}${clock.format(end)}</time>
  </span>`;
}

function estimate(row, t) {
  return row ? html`<span class="estimate">${formatMinutes(row.minutes,t)}${row.temperature
    ? ` · ${row.temperature} °C` : ""}</span>` : nothing;
}

function choice(card, role, value, row) {
  const program = role === "program_select";
  const state = card.stateObj(role)?.state;
  const disabled = !state || state === "unavailable" || card._serviceBusy;
  const label = !program && value === "none"
    ? card.t("cycle_standard") : card.displayOf(role, card.device, value);
  return html`<button type="button" class="choice"
      data-program=${program ? value : nothing} data-extra=${program ? nothing : value}
      aria-pressed=${String(value === state)} ?disabled=${disabled}
      @click=${() => state !== value && card.selectRoleOption(role, value)}>
    ${program ? html`<ha-icon aria-hidden="true" icon=${"mdi:" + (ICONS[value] || "dishwasher")}></ha-icon>` : nothing}
    <span class="choice-label">${label}${estimate(row, card.t)}</span>
    ${value === state ? html`<ha-icon class="chosen" icon="mdi:check" aria-hidden="true"></ha-icon>` : nothing}
  </button>`;
}

export function selectedPreview(card) {
  const mode = card.stateOf("program_select");
  // "none" is a valid extra. The generic state helper treats it as an empty reading.
  const extra = card.hasRole("extra_option") ? card.stateObj("extra_option")?.state : "none";
  return card.attrOf("program_select", "cycle_previews")?.[mode]?.[extra];
}

export function programmePicker(card, modes) {
  const t = card.t;
  const table = card.attrOf("program_select", "cycle_previews") || {};
  const mode = card.stateOf("program_select");
  const plan = modes.includes(mode) && selectedPreview(card);
  const extra = card.hasRole("extra_option") ? card.stateObj("extra_option")?.state : "none";
  const usage = modes.includes(mode) && estimateSummary(
    card.attrOf("program_select", "cycle_estimates"), mode, extra,
    card.hass?.locale?.language || card.hass?.language,
  );
  const hasDefaults = modes.some(m => table[m]?.none);
  return html`<section class="section planner">
    <div class="picker-title">
      <h3 class="section-title"><ha-icon icon="mdi:dishwasher"></ha-icon>${t("program")}</h3>
      ${hasDefaults ? html`<span>${t("cycle_base")}</span>` : nothing}
    </div>
    <div class="programmes" role="group" aria-label=${t("program")}>
      ${modes.map(m => choice(card, "program_select", m, table[m]?.none))}
    </div>
    ${plan ? html`<div class="cycle-plan" aria-live="polite">
      <div class="duration"><span>${t("cycle_plan")}</span>
        <strong>${formatMinutes(plan.minutes, t)}</strong>
        ${plan.temperature ? html`<span class="heat"><ha-icon icon="mdi:thermometer"></ha-icon>${plan.temperature} °C</span>` : nothing}
      </div>
      ${plan.stages?.length ? html`<ol aria-label=${t("stage")}>
        ${plan.stages.map(step => html`<li>${t("stage_"+step)}</li>`)}
      </ol>` : nothing}
      ${card._schedule ? nothing : finishTime(card, plan.minutes)}
    </div>` : nothing}
    ${usage ? html`<div class="cycle-usage" aria-live="polite">
      <div class="usage-title">
        <span>${usage.title}</span>
        ${usage.url ? html`<a href=${usage.url} target="_blank" rel="noreferrer">
          ${usage.source}<ha-icon icon="mdi:open-in-new"></ha-icon>
        </a>` : html`<span>${usage.source}</span>`}
      </div>
      ${usage.water ? html`<span><ha-icon icon="mdi:water-outline"></ha-icon>${usage.water}</span>` : nothing}
      ${usage.energy ? html`<span><ha-icon icon="mdi:flash-outline"></ha-icon>${usage.energy}</span>` : nothing}
      ${usage.total ? html`<strong>≈ ${usage.total}</strong>` : nothing}
    </div>` : nothing}
  </section>`;
}

export function extraPicker(card, extras) {
  const t = card.t;
  const mode = card.stateOf("program_select");
  const rows = card.attrOf("program_select", "cycle_previews")?.[mode];
  if (extras.length === 1 && extras[0] === "none") {
    return html`<p class="option-note">${t("cycle_no_extra")}</p>`;
  }
  return html`<div class="extra-choices" role="group" aria-label=${t("cmd_addFuncEU")}>
    ${extras.map(e => choice(card, "extra_option", e, rows?.[e]))}
  </div>`;
}

export const plannerStyles = css`
  .planner { border-top: 1px solid var(--divider-color, #ddd); }
  .picker-title, .cycle-plan, .duration, .heat, .cycle-plan ol, .cycle-plan li {
    display:flex; align-items:center; flex-wrap:wrap;
  }
  .picker-title { justify-content:space-between; gap:4px 12px; margin-bottom:14px; }
  .picker-title .section-title { margin:0; }
  .picker-title span, .estimate, .option-note, .finish, .duration > span:first-child {
    color:var(--hb-muted); font-size:13px; font-weight:400;
  }
  .programmes, .extra-choices { display:grid; gap:8px; grid-template-columns:repeat(4,minmax(0,1fr)); }
  .extra-choices { grid-template-columns:repeat(2,minmax(0,1fr)); margin-bottom:10px; }
  button.choice { padding:12px 14px; text-align:start; min-height:46px; gap:12px;
    justify-content:flex-start; font-size:15px; background:transparent; }
  .choice-label { min-width:0; overflow-wrap:anywhere; line-height:1.35; }
  .choice ha-icon { color:var(--hb-muted); flex:none; --mdc-icon-size:24px; }
  .choice .chosen { margin-left:auto; --mdc-icon-size:18px; }
  button.choice[aria-pressed=true] {
    border-color:var(--hb-accent);
    background:color-mix(in srgb,var(--hb-accent) 10%,transparent);
  }
  .choice[aria-pressed=true] ha-icon, .heat ha-icon { color:var(--hb-accent); }
  .estimate { display:block; font-variant-numeric:tabular-nums; margin-top:3px; }
  .cycle-plan { margin-top:16px; gap:12px 20px; justify-content:space-between;
    background:color-mix(in srgb,var(--hb-accent) 6%,transparent);
    padding:13px 15px; border-radius:8px; font-variant-numeric:tabular-nums; }
  .duration { gap:3px 12px; }
  .cycle-usage, .usage-title, .cycle-usage > span, .usage-title a {
    display:flex; flex-wrap:wrap; align-items:center; gap:4px;
  }
  .cycle-usage { margin-top:14px; gap:6px 16px; font-variant-numeric:tabular-nums; }
  .cycle-usage > span { flex-wrap:nowrap; }
  .cycle-usage strong { margin-inline-start:auto; }
  .cycle-usage ha-icon { color:var(--hb-accent); --mdc-icon-size:18px; }
  .usage-title { width:100%; justify-content:space-between; color:var(--hb-muted); font-size:13px; }
  .usage-title a { color:var(--hb-accent); }
  .usage-title ha-icon { --mdc-icon-size:14px; }
  .duration strong { font-size:20px; font-weight:600; }
  .heat { gap:3px; font-size:16px; }
  .heat ha-icon { --mdc-icon-size:18px; }
  .finish time { color:var(--primary-text-color); font-weight:600; white-space:nowrap; }
  .cycle-plan ol { list-style:none; margin:0; padding:0; gap:4px 0; font-size:14px; }
  .cycle-plan li { flex-wrap:nowrap; }
  .cycle-plan li+li::before { content:""; width:6px; height:6px; margin:0 12px 0 10px;
    border:solid var(--hb-accent); border-width:1.5px 1.5px 0 0; transform:rotate(45deg); }
  .door-exclusion { color:var(--hb-muted); margin:4px 0 0; font-size:13px; }
  .firmware { display:flex; gap:8px; align-items:center; color:var(--hb-muted); font-size:13px; }
  @container dishwasher (max-width: 990px) {
    .programmes { grid-template-columns:repeat(2,minmax(0,1fr)); }
    .cycle-plan ol { order:3; width:100%; }
  }
  @container dishwasher (max-width: 540px) {
    .programmes, .extra-choices { gap:6px; }
    button.choice { padding:10px; gap:7px; font-size:14px; }
    .choice ha-icon { --mdc-icon-size:19px; }
    .choice .chosen { display:none; }
    .choice[aria-pressed=true] { box-shadow:inset 3px 0 var(--hb-accent); }
    .estimate { font-size:12px; }
    .cycle-plan { gap:8px; margin-top:12px; padding:12px; }
    .cycle-plan ol { font-size:13px; }
  }
  @container dishwasher (max-width: 365px) {
    .choice ha-icon { display:none; }
  }
`;
