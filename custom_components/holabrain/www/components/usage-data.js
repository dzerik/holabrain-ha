/** Report dates are HA calendar dates. Never reinterpret them in the browser's zone. */
export function validDate(key) {
  if (typeof key !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(key)) return false;
  const parsed = new Date(key + "T00:00:00Z");
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().startsWith(key);
}

export function dateAt(key) {
  return new Date((key.length === 7 ? key + "-01" : key) + "T00:00:00Z");
}

export function amount(value) {
  return Number.isFinite(value) && value >= 0;
}

/** The report may have been collected yesterday. Its last bucket is still partial. */
export function series(attributes, period, today) {
  const attrs = attributes || {};
  const asOf = validDate(attrs.history_as_of) && attrs.history_as_of < today
    ? attrs.history_as_of : today;
  const monthly = period === "month";
  const end = monthly ? asOf.slice(0, 7) : asOf;
  const data = new Map();
  if (attrs.history_period === period && Array.isArray(attrs.history)) {
    for (const point of attrs.history) {
      const key = point?.date;
      if (typeof key !== "string" || !validDate(monthly ? key + "-01" : key)) continue;
      if (key < end && amount(point.value)) data.set(key, point.value);
    }
  }
  const keys = [...data.keys()].sort();
  const slots = [];
  if (keys.length) {
    // Keep missing dates visible without expanding a corrupt report over many years.
    const cursor = dateAt(keys.at(-1));
    while (slots.length < (monthly ? 12 : 31)) {
      const key = cursor.toISOString().slice(0, end.length);
      if (key < keys[0]) break;
      slots.unshift({key, value:data.get(key), cost:attrs.history_costs?.[key]});
      if (monthly) cursor.setUTCMonth(cursor.getUTCMonth() - 1);
      else cursor.setUTCDate(cursor.getUTCDate() - 1);
    }
  }
  return slots;
}

export function observedCycles(raw) {
  const days = new Map(), programs = new Map();
  let total = 0;
  for (const cycle of Array.isArray(raw) ? raw.slice(-60) : []) {
    const finished = cycle?.finished;
    if (typeof finished !== "string" || !Number.isFinite(Date.parse(finished))) continue;
    const day = finished.slice(0, 10);
    if (!validDate(day)) continue;
    const name = typeof cycle.program === "string" ? cycle.program : "";
    programs.set(name, (programs.get(name) || 0) + 1);
    days.set(day, (days.get(day) || 0) + 1);
    total++;
  }
  return {total, days, programs:[...programs].sort((a,b) => b[1] - a[1])};
}

/** One report row per matching date, even if several cycles finished that day. */
export function average(slots, days) {
  let total = 0, cycles = 0;
  for (const {key, value} of slots) {
    if (!days.has(key) || !amount(value)) continue;
    total += value;
    cycles += days.get(key);
  }
  return cycles && amount(total) ? {cycles, value:total / cycles} : null;
}
