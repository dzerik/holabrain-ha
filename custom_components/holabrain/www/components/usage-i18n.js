/** Labels for the statistics tab. Entity and programme names come from HA. */
const EN = {
  energy:"Electricity", water:"Water", total:"Report total", missing:"No reading",
  day:"By day", month:"By month", empty:"No consumption reports yet.",
  full:"Charts show completed periods. Report totals may include the current period.",
  axis:"Use the arrow keys to explore dates", waiting:"No completed periods yet.",
  kWh:"kWh", L:"L",
  vs:"Change from", period:"Chart interval",
  programs:"Recent programmes", unknown:"Unknown programme", count:"Cycles observed by HA",
  average:"Estimated per cycle", sample:"Cycles in sample",
  caveat:"Based on daily totals for dates with observed completions. Standby use and missed cycles can affect the average.",
  import:"Import into HA", confirm:"Import days", cancel:"Cancel", busy:"Importing…",
  explain:"Add completed days from this appliance’s report to Home Assistant long-term statistics? Existing entries are kept.",
  failed:"Could not import the report. Check that Recorder is running and try again.",
  imported:"Days added", unchanged:"No new days to import.",
};
const RU = {
  energy:"Электроэнергия", water:"Вода", total:"Всего в отчёте", missing:"Нет данных",
  day:"По дням", month:"По месяцам", empty:"Отчётов о расходе пока нет.",
  full:"На графиках только завершённые периоды. Итог отчёта может включать текущий период.",
  axis:"Переключайте даты стрелками", waiting:"Завершённых периодов пока нет.",
  kWh:"кВт·ч", L:"л",
  vs:"Изменение к", period:"Шаг графика",
  programs:"Последние программы", unknown:"Программа неизвестна", count:"Циклов замечено в HA",
  average:"Примерно за цикл", sample:"Циклов в расчёте",
  caveat:"В расчёт входят сутки, за которые есть расход и завершения циклов в HA. На среднее влияют режим ожидания и пропущенные циклы.",
  import:"Импорт в HA", confirm:"Импортировать", cancel:"Отмена", busy:"Импорт…",
  explain:"Добавить завершённые дни из отчёта прибора в долгосрочную статистику Home Assistant? Существующие записи сохранятся.",
  failed:"Не удалось импортировать отчёт. Проверьте работу Recorder и повторите попытку.",
  imported:"Добавлено дней", unchanged:"Новых дней для импорта нет.",
};

export function usageLabels(language) {
  return language === "ru" ? RU : EN;
}
