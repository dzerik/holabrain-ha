/** Render exactly one advertised variant. Unknown consumption never means zero. */
const TEXT = {
  en: ["Estimated use", "Manual", "Appliance profile", "L", "kWh"],
  ru: ["Ориентировочный расход", "Руководство", "Профиль прибора", "л", "кВт·ч"],
  be: ["Прыкладны расход", "Інструкцыя", "Профіль прыбора", "л", "кВт·г"],
  kk: ["Болжамды шығын", "Нұсқаулық", "Құрылғы профилі", "л", "кВт·сағ"],
  uz: ["Taxminiy sarf", "Qo‘llanma", "Qurilma profili", "l", "kVt·soat"],
};

function amount(value, formatter) {
  if (!formatter) return null;
  const valid = n => Number.isFinite(n) && n >= 0;
  if (valid(value)) return formatter.format(value);
  if (Array.isArray(value) && value.length === 2 && value.every(valid) && value[0] <= value[1]) {
    return value.map(formatter.format).join("–");
  }
  return null;
}

export function estimateSummary(table, mode, extra, language = "en") {
  const row = table?.[mode]?.[extra];
  if (!["manual", "profile"].includes(row?.source)) return null;
  const code = language.slice(0, 2).toLowerCase();
  const locale = TEXT[code] ? code : "en";
  const [title, manual, profile, litres, kwh] = TEXT[locale];
  const number = new Intl.NumberFormat(locale);
  const money = /^[A-Z]{3}$/.test(row.currency)
    ? new Intl.NumberFormat(locale, { style: "currency", currency: row.currency }) : null;
  const water = amount(row.water_l, number);
  const energy = amount(row.energy_kwh, number);
  if (!water && !energy) return null;
  const total = water && energy ? amount(row.total_cost, money) : null;
  function resource(value, unit, cost) {
    if (!value) return null;
    const price = total ? null : amount(cost, money);
    return value + " " + unit + (price ? " (" + price + ")" : "");
  }
  return {
    title,
    source: row.source === "profile" ? profile : manual,
    url: row.source === "manual" && /^https:\/\//.test(row.source_url) ? row.source_url : null,
    water: resource(water, litres, row.water_cost),
    energy: resource(energy, kwh, row.energy_cost),
    total,
  };
}
