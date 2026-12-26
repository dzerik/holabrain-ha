// Inlined alongside the simulator in the offline HTML report.
function switchView(report, open) {
  const data = report.graph.weex;
  const toggle = el("switchView");
  toggle.hidden = !data || !report.groups.length;
  toggle.textContent = open ? "К графу" : "Команды Weex" + (data ? " · " + data.commands.length : "");
  toggle.onclick = () => switchView(report, !open);
  el("pageTitle").textContent = open ? "Команды Weex" : "Конечный автомат прибора";
  el("catalogue").hidden = !open;
  el("machine").hidden = el("axis").hidden = el("evidence").hidden = open;
  el("command").replaceChildren();
  if (!open) return fill();
  const errors = data.files.filter((f) => f.format === "parse-error");
  const count = data.commands.reduce((n, c) => n + c.sites.length, 0);
  el("source").textContent =
    "Файлов JS · " +
    data.files.length +
    "   /   Мест вызова · " +
    count +
    "   /   Ошибок разбора · " +
    errors.length;
  if (errors.length)
    add(el("source"), "span", " · " + errors.map((e) => e.file).join(", "), "screenGuard");
  const search = el("findField"),
    file = el("screenFile"),
    filter = el("resolution");
  search.value = filter.value = "";
  file.replaceChildren();
  add(file, "option", "Все экраны").value = "";
  const names = new Set(data.commands.flatMap((c) => c.sites.map((s) => s.file)));
  for (const name of [...names].sort()) add(file, "option", name);
  function refresh() {
    const list = el("matches");
    list.replaceChildren();
    const q = search.value.toLowerCase().trim();
    let matches = 0;
    for (const cmd of data.commands) {
      const sites = cmd.sites.filter((s) => !file.value || s.file === file.value);
      if (!sites.length) continue;
      const partial = cmd.unknown.length || cmd.fields.some((f) => f.value === null);
      const conditional = cmd.fields.some((f) => f.condition);
      if (
        (filter.value === "partial" && !partial) ||
        (filter.value === "conditional" && !conditional) ||
        (filter.value === "literal" && (partial || conditional))
      )
        continue;
      const keys = [...new Set(cmd.fields.map((f) => f.key))];
      const label =
        keys.filter((k) => k !== "control_type").join(", ") ||
        cmd.fields
          .find((f) => f.key === "control_type")
          ?.reference?.split(".")
          .at(-1) ||
        keys[0] ||
        "Параметры неизвестны";
      const words = [
        cmd.action,
        ...sites.map((s) => s.file),
        ...cmd.references,
        ...cmd.fields.flatMap((f) => [f.key, f.value, f.condition, f.reference]),
      ].join(" ");
      if (!words.toLowerCase().includes(q)) continue;
      const btn = add(list, "button", "");
      btn.setAttribute("aria-pressed", "false");
      add(btn, "span", cmd.action + " · " + sites[0].file, "small");
      add(btn, "b", label);
      const quality = partial ? "Неполный разбор" : conditional ? "С условиями" : "Без переменных";
      add(btn, "span", quality + (sites.length > 1 ? " · Вызовов " + sites.length : ""), "small");
      btn.onclick = () => {
        list.querySelector("[aria-pressed=true]")?.setAttribute("aria-pressed", "false");
        btn.setAttribute("aria-pressed", "true");
        commandDetail(cmd, sites, data.files);
      };
      matches += sites.length;
    }
    el("totals").textContent = "Групп " + list.childElementCount + " · Вызовов " + matches;
    if (matches) list.firstElementChild.click();
    else
      el("command").textContent = count
        ? "Ничего не найдено. Измените фильтры."
        : "Вызовы luaControl и luaQuery не обнаружены. Плагин может использовать другой способ отправки.";
    list.scrollTop = 0;
  }
  search.oninput = file.onchange = filter.onchange = refresh;
  refresh();
}

function commandDetail(cmd, sites, files) {
  const box = el("command");
  box.replaceChildren();
  const line = add(box, "div", "", "screenLine");
  add(line, "h2", cmd.action);
  add(line, "span", cmd.action === "luaControl" ? "Запись" : "Запрос", "small");
  add(box, "p", "Возможные параметры из кода экрана. Наличие функции на приборе не проверено.", "small");
  add(box, "h3", "Параметры");
  for (const f of cmd.fields) {
    const row = add(box, "div", "", "screenField");
    add(row, "code", f.key + " = " + (f.value === null ? "?" : JSON.stringify(f.value)));
    if (f.condition) add(row, "div", "При условии " + f.condition, "screenGuard");
    const refs = [
      f.reference,
      f.keyModule != null ? "ключ · модуль " + f.keyModule : "",
      f.module != null ? "значение · модуль " + f.module : "",
    ].filter(Boolean);
    if (refs.length) add(row, "div", refs.join("   /   "), "small");
  }
  const reasons = {
    key: "вычисляемый ключ",
    expression: "выражение",
    sequence: "цепочка присваиваний",
    params: "аргумент params",
    property: "свойство",
    override: "возможная перезапись параметров",
  };
  if (cmd.unknown.length)
    add(box, "p", "Не разобрано · " + cmd.unknown.map((k) => reasons[k] || k).join(", "), "screenGuard");
  if (cmd.references.length) add(box, "code", cmd.references.join(", "));
  if (!cmd.fields.length && !cmd.unknown.length) add(box, "p", "Пустой объект");
  add(box, "h3", "Место вызова");
  const select = add(box, "select", "");
  select.setAttribute("aria-label", "Исходный файл и позиция");
  for (const s of sites) add(select, "option", s.file + " · " + locationOf(s));
  const evidence = add(box, "div", "");
  select.onchange = () => {
    evidence.replaceChildren();
    const site = sites[select.selectedIndex];
    const info = files.find((f) => f.file === site.file);
    add(evidence, "p", "Байты [" + site.start + ", " + site.end + ") · " + info.format, "small");
    add(evidence, "code", "SHA-256 " + info.sha256);
    add(
      evidence,
      "p",
      "Выберите исходный файл для подсветки вызова. Файл остаётся в браузере.",
      "small",
    );
    const source = add(evidence, "input", "");
    source.type = "file";
    source.setAttribute("aria-label", "Открыть исходный файл");
    const preview = add(evidence, "pre", "");
    preview.hidden = true;
    source.onchange = async () => {
      const file = source.files[0];
      preview.hidden = !file;
      if (!file) return;
      preview.textContent = "Проверка…";
      try {
        const bytes = await file.arrayBuffer();
        const digest = await crypto.subtle.digest("SHA-256", bytes);
        if (file !== source.files[0]) return;
        const hash = Array.from(new Uint8Array(digest), (n) => n.toString(16).padStart(2, "0")).join("");
        if (hash !== info.sha256) {
          preview.textContent = "SHA-256 не совпадает. Выберите файл из той же версии плагина.";
          return;
        }
        const read = (a, b) => new TextDecoder().decode(bytes.slice(Math.max(0, a), b));
        preview.textContent = read(site.start - 130, site.start);
        add(preview, "mark", read(site.start, site.end));
        preview.append(read(site.end, site.end + 130));
      } catch {
        preview.textContent =
          "Не удалось проверить файл. Откройте отчёт локально в современном браузере.";
      }
    };
  };
  select.onchange();
}
