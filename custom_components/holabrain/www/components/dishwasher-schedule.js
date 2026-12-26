/** Appliance timer. The service recomputes the appointment from the current HA draft. */
import { css, html, nothing } from "../lit-base.js";
import { formatMinutes } from "../i18n.js";
import { selectedPreview } from "./dishwasher-planner.js";

const MINUTE = 60000;
const HOUR = 60 * MINUTE;

// A datetime-local value belongs to the HA zone, which can differ from the browser's.
// Try both offsets around a DST change and accept only an unambiguous round trip.
function clockIn(timeZone) {
  const format = new Intl.DateTimeFormat("en-GB", {
    timeZone, year:"numeric", month:"2-digit", day:"2-digit",
    hour:"2-digit", minute:"2-digit", hourCycle:"h23",
  });
  const wall = ms => {
    const p = Object.fromEntries(format.formatToParts(ms).map(({type, value}) => [type, value]));
    return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
  };
  const instant = local => {
    const naive = Date.parse(local + "Z");
    if (!Number.isFinite(naive)) return null;
    const matches = new Set();
    for (const sample of [naive - 24 * HOUR, naive, naive + 24 * HOUR]) {
      const offset = Date.parse(wall(sample) + "Z") - sample;
      if (wall(naive - offset) === local) matches.add(naive - offset);
    }
    return matches.size === 1 ? matches.values().next().value : null;
  };
  return {wall, instant};
}

function preview(form, minutes, timeZone) {
  if (!timeZone) return null;
  const {wall, instant} = clockIn(timeZone);
  const now = Date.now();
  let hours = form.hours;
  if (form.finish) {
    const deadline = instant(form.deadline);
    if (!minutes || !deadline) return null;
    hours = Math.floor((deadline - now - minutes * MINUTE) / HOUR);
  }
  if (!Number.isInteger(hours) || hours < 1 || hours > 24) return null;
  const start = now + hours * HOUR;
  const day = ms => Date.parse(wall(ms).slice(0, 10));
  if (day(start) - day(now) > 24 * HOUR || instant(wall(start)) === null) return null;
  return {hours, start, end: minutes ? start + minutes * MINUTE : null};
}

function time(card, ms) {
  const text = new Intl.DateTimeFormat(card.hass.locale?.language, {
    timeZone: card.hass.config.time_zone, day:"numeric", month:"short",
    hour:"2-digit", minute:"2-digit", hourCycle:"h23",
  }).format(ms);
  return html`<time datetime=${new Date(ms).toISOString()}>${text}</time>`;
}

function pending(card, id, confirming) {
  const t = card.t;
  const value = card.attrOf("program_select", "delay_remaining");
  const reported = Date.parse(card.stateObj("program_select")?.last_updated);
  const now = Date.now();
  const start = (Number.isFinite(reported) ? Math.min(reported, now) : now) + value * MINUTE;
  const left = Math.ceil((start - now) / MINUTE);
  const cancel = () => card.callService("holabrain", "cancel_dishwasher_schedule", {entity_id: id});
  return html`<section class="schedule pending">
    <strong data-schedule="countdown" role="status">
      ${Number.isInteger(value) && left > 0
        ? html`${t("delay_until")} ${formatMinutes(left, t)}
            ${card.hass.config?.time_zone ? time(card, start) : nothing}`
        : t("delay_wait")}
    </strong>
    ${confirming ? html`
      <button ?disabled=${card._serviceBusy} @click=${() => card._schedule = null}>
        ${t("delay_back")}
      </button>
      <button data-schedule="confirm" ?disabled=${card._serviceBusy} @click=${cancel}>
        ${t("delay_confirm")}
      </button>` : html`
      <button data-schedule="cancel" ?disabled=${card._serviceBusy}
        @click=${() => card._schedule = {id, cancel:true}}>${t("delay_cancel")}</button>`}
  </section>`;
}

export function scheduleControl(card) {
  const id = card.entityIdFor("program_select");
  if (!card.device.visibleEntityIds.includes(id) ||
      !card.attrOf("program_select", "delay_supported") ||
      card.stateObj("program_select")?.state === "unavailable") return nothing;
  const local = card._schedule?.id === id ? card._schedule : null;
  if (card._status === "delay") return pending(card, id, local?.cancel);
  if (card._status !== "standby") return nothing;
  const t = card.t;
  const form = local?.cancel ? null : local;
  const timeZone = card.hass.config?.time_zone;
  const minutes = selectedPreview(card)?.minutes;
  const plan = form && preview(form, minutes, timeZone);
  const update = patch => card._schedule = {...form, ...patch};
  const submit = async () => {
    const when = form.finish ? {finish_by: form.deadline} : {delay_hours: form.hours};
    if (await card.callService("holabrain", "schedule_dishwasher", {entity_id: id, ...when})) {
      card._schedule = null;
    }
  };
  return html`<section class="schedule">
    <button class="delay-toggle" data-schedule="open" aria-expanded=${Boolean(form)}
      ?disabled=${card._serviceBusy}
      @click=${() => card._schedule = form ? null : {id, hours:1, finish:false, deadline:""}}>
      <ha-icon icon="mdi:clock-outline"></ha-icon>${t("state_delay")}
      <ha-icon icon=${form ? "mdi:chevron-up" : "mdi:chevron-down"}></ha-icon>
    </button>
    ${form ? html`
      <div class="delay-options" role="group" aria-label=${t("state_delay")}>
        <button aria-pressed=${!form.finish} @click=${() => update({finish:false})}>
          ${t("delay_after")}
        </button>
        <button data-schedule="finish" aria-pressed=${form.finish} ?disabled=${!minutes}
          @click=${() => update({finish:true})}>${t("delay_finish")}</button>
        ${form.finish
          ? html`<input type="datetime-local" data-schedule="deadline" .value=${form.deadline}
              aria-label=${t("delay_finish")} @change=${e => update({deadline:e.target.value})}>`
          : html`<select data-schedule="hours" aria-label=${t("delay_after")}
              @change=${e => update({hours:Number(e.target.value)})}>
              ${Array.from({length:24}, (_,i) => html`<option value=${i+1}
                ?selected=${i+1 === form.hours}>${i+1} ${t("hours_short")}</option>`)}
            </select>`}
      </div>
      <div class="delay-result">
        <div data-schedule="preview" aria-live="polite">
          ${plan ? html`<strong>${t("delay_start")} ${time(card, plan.start)}</strong>
            ${plan.end ? html` · ${t("cycle_end")} ${time(card, plan.end)}` : nothing}`
            : t("delay_invalid")}
          <small>${timeZone} · ${!minutes ? t("delay_no_duration") : t("delay_round")}</small>
        </div>
        <button class="primary" data-schedule="submit" @click=${submit}
          ?disabled=${!plan || card._serviceBusy || !card.stateOf("program_select") || card.isOn("door")}>
          ${t("delay_set")}
        </button>
      </div>` : nothing}
  </section>`;
}

export const scheduleStyles = css`
  .schedule { padding: 4px 24px; border-top: 1px solid var(--divider-color); }
  .schedule button, .schedule input, .schedule select { min-height: 42px; }
  .schedule .delay-toggle { padding-inline: 0; border: 0; color: var(--hb-accent);
    background: transparent; gap: 8px; }
  .delay-options, .delay-result, .schedule.pending { display: flex; flex-wrap: wrap;
    align-items: center; gap: 8px; padding-block: 8px; }
  .delay-options [aria-pressed=true] { border-color: var(--hb-accent); color: var(--hb-accent); }
  .delay-options input, .delay-options select { background: var(--card-background-color);
    color: inherit; border: 1px solid var(--divider-color); border-radius: 10px;
    min-width: 0; max-width: 100%; padding-inline: 10px; font: inherit; }
  .delay-result, .schedule.pending { padding-bottom: 14px; justify-content: space-between; }
  .delay-result div, .schedule.pending strong { flex: 1 1 230px; line-height: 1.6; }
  .delay-result small, .schedule.pending time { display: block; color: var(--hb-muted);
    font-size: 13px; font-weight: normal; }
  @container dishwasher (max-width: 480px) {
    .schedule { padding-inline: 14px; }
    .delay-options input, .delay-result button { width: 100%; }
  }
`;
