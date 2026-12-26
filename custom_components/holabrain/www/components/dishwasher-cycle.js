/** Derive one display state from the HA snapshot used by both dashboard and panel. */
const DEFAULT_STAGES = ["pre_wash", "main_wash", "rinse", "drying"];

function cycleStatus({available, power, fault, delayActive, stage, running}) {
  if (!available) return "offline";
  if (power === "off") return "off";
  if (fault && fault !== "none") return "fault";
  if (delayActive) return "delay";
  if (stage === "finished") return "finished";
  if (running === "on") return "running";
  // HA reports the switch as unknown outside a cycle, and off during a pause.
  if (running === "off") return "paused";
  return stage && stage !== "idle" ? "uncertain" : "standby";
}

export function confirmedStages(stage, plan, options) {
  // Enum options describe the appliance vocabulary. Only a live plan gives order.
  if (!stage || !Array.isArray(plan) || !plan.includes(stage)) return [];
  const allowed = Array.isArray(options) ? options : DEFAULT_STAGES;
  const valid = plan.every(id => typeof id === "string" && id &&
    id !== "idle" && id !== "finished" && allowed.includes(id));
  return valid && new Set(plan).size === plan.length ? plan : [];
}

const MINUTES = new Map([
  ["μs", 1 / 60000000], ["ms", 1 / 60000], ["s", 1 / 60],
  ["min", 1], ["h", 60], ["d", 1440], ["w", 10080],
]);

function remainingMinutes(value, unit = "min") {
  if (!Number.isFinite(value) || value < 0) return null;
  const minutes = value * MINUTES.get(unit);
  return Number.isFinite(minutes) ? minutes : null;
}

export function dishwasherCycle(snapshot) {
  const status = cycleStatus(snapshot);
  const active = status === "running" || status === "paused";
  const stage = (active || status === "uncertain") && snapshot.stage !== "idle"
    ? snapshot.stage ?? null : null;
  const showProgram = status !== "offline" && status !== "off";
  const useDraft = status === "standby" && snapshot.draft;
  return {
    status,
    active,
    stage,
    stages: active ? confirmedStages(stage, snapshot.plan, snapshot.options) : [],
    programRole: showProgram ? (useDraft ? "program_select" : "program") : null,
    minutes: active ? remainingMinutes(snapshot.remaining, snapshot.unit) : null,
  };
}
