/** Text for the appliance maintenance log. */
const EN = {
  empty: "No appliances with a maintenance sensor.",
  due: "Maintenance due", ok: "Up to date", unknown: "Status unknown",
  unavailable: "Unavailable", filter: "Filter", clean: "Cleaning", remaining: "Filter life left",
  levels: ["Excellent", "Good", "Clean the filter"],
  applianceDue: "The appliance recommends cleaning.",
  minutes: "Wash time", cleanedAt: "Last cleaning", cycles: "Cycles since cleaning",
  appliance: "Appliance counter", observed: "Observed by Home Assistant",
  counter: "Appliance counter", manual: "Manual entry",
  reminder: "Reminder", off: "Off", interval: "Cycles between reminders",
  salt: "Salt", rinse_aid: "Rinse aid", low: "Refill needed", enough: "Sufficient",
  history: "History", count: "Appliance refill count", estimate: "Next refill estimate",
  cleaned: "Log cleaning", refill: "Log refill",
  confirm: {
    cleaned: "Record cleaning now?", salt: "Record a salt refill now?",
    rinse_aid: "Record a rinse aid refill now?", reminder: "Cleaning reminder",
  },
  local: "Saved only in Home Assistant. This won’t reset the appliance or its counters.",
  range: "Enter 1 to 999 cycles, or 0 to turn reminders off.",
  cancel: "Cancel", save: "Save", busy: "Saving…", saved: "Saved in Home Assistant.",
  error: "Couldn’t save the entry. Try again.",
};

const RU = {
  empty: "Нет приборов с датчиком обслуживания.",
  due: "Нужно обслуживание", ok: "Всё в порядке", unknown: "Нет данных о состоянии",
  unavailable: "Недоступно", filter: "Фильтр", clean: "Очистка", remaining: "Ресурс фильтра",
  levels: ["Отличное состояние", "Хорошее состояние", "Пора очистить"],
  applianceDue: "Прибор рекомендует очистку.",
  minutes: "Время мойки", washerMinutes: "Время стирки", cleanedAt: "Последняя очистка",
  cycles: "Циклов после очистки", appliance: "По счётчику прибора",
  observed: "По наблюдениям Home Assistant", counter: "Счётчик прибора", manual: "Вручную",
  reminder: "Напоминание", off: "Выкл.", interval: "Интервал в циклах",
  salt: "Соль", rinse_aid: "Ополаскиватель", low: "Нужно пополнить", enough: "Достаточно",
  history: "История", count: "Заправок по счётчику", estimate: "Прогноз заправки",
  cleaned: "Отметить очистку", refill: "Отметить заправку",
  confirm: {
    cleaned: "Отметить очистку сейчас?", salt: "Отметить заправку соли сейчас?",
    rinse_aid: "Отметить заправку ополаскивателя сейчас?", reminder: "Напоминание об очистке",
  },
  local: "Запись сохранится только в Home Assistant. Настройки и счётчики прибора не сбросятся.",
  range: "Укажите от 1 до 999 циклов. Чтобы отключить напоминание, введите 0.",
  cancel: "Отмена", save: "Сохранить", busy: "Сохраняем…", saved: "Сохранено в Home Assistant.",
  error: "Не удалось сохранить запись. Повторите попытку.",
};

export function maintenanceLabels(hass) {
  const language = hass?.locale?.language || hass?.language || "en";
  return language.toLowerCase().startsWith("ru") ? RU : EN;
}
