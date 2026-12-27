// Locale changes affect this view only. Card titles require explicit --locale.
function setupScreens(rows, preferred) {
  if (!rows.length) return;
  const byKey = new Map(fields.map(field => [field.key,field]));
  const labels = {program:"Программа",option:"Вариант",group:"Группа",field:"Поле",screen:"Экран"};
  const locales = new Set(rows.flatMap(r=>Object.keys(r.labels)));
  const select = $("languages");
  for (const locale of [...new Set([preferred,"ru","en",...locales])]) {
    if (locales.has(locale)) add(select,"option",locale === "und" ? "Оригинал" : locale.toUpperCase()).value=locale;
  }
  select.hidden = !locales.size;
  const groups = new Map();
  const groupOf = r => r.screen || (r.kind === "program" && r.key ? join([r.group, r.key]) : r.group) || "Без привязки";
  for (const row of rows) {
    const group=groupOf(row);
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(row);
    const field = byKey.get(row.key);
    if (field) {
      const hint = join([group,row.group !== group ? row.group : "",row.code,
        ...new Set(Object.values(row.labels))]);
      add(field.details,"p",hint);
    }
  }
  const buttons = new Map();
  let active="";
  function title(row) {
    const lang=[select.value,"und","en","ru",...Object.keys(row.labels)].find(l=>row.labels[l]);
    return [row.labels[lang] || row.key || row.group || row.screen,
      lang && lang!=="und" && lang!==select.value ? lang.toUpperCase() : ""];
  }
  function focus(key) {
    $("filter").value="all";
    $("search").value=key;
    mode(true);
    const field=byKey.get(key);
    field.details.open=true;
    field.row.scrollIntoView({block:"center"});
    field.details.querySelector("summary").focus({preventScroll:true});
  }
  function render() {
    const search=$("screen-search").value.trim().toLowerCase();
    const kind=$("screen-kind").value;
    const container=$("screen-rows");
    container.replaceChildren();
    let count=0;
    for (const [name, group] of groups) {
      const heading=group.find(row=>row.kind==="screen" && row.screen===name);
      const pretty=heading ? title(heading)[0] : name;
      buttons.get(name).textContent=pretty+" · "+group.length;
      if (active && name!==active) continue;
      let shown=0;
      for (const row of group) {
        if (kind && row.kind!==kind) continue;
        if (!join([row.screen,row.group,row.key,row.code,...Object.values(row.labels)]).toLowerCase().includes(search)) continue;
        if (!shown++) add(container,"h3",pretty);
        count++;
        const article=add(container,"article");
        const line=add(article,"div","","row");
        const [text,fallback]=title(row);
        add(line,"strong",join([text,fallback]));
        if (row.key && byKey.has(row.key)) add(line,"button",row.key).onclick=()=>focus(row.key);
        const at=row.at;
        const origin=join([at.file,at.module!=null ? "Модуль "+at.module : "",at.line+":"+at.column]);
        add(article,"small",join([labels[row.kind],row.group!==name?row.group:"",row.code!==""?"Код "+row.code:"",origin]));
      }
    }
    $("screen-count").textContent="Показано "+count+" из "+rows.length+
      ". Подписи из плагина. Наличие функции на приборе требует проверки.";
    for (const [name,button] of buttons) button.setAttribute("aria-pressed",String(name===active));
  }
  for (const name of ["",...groups.keys()]) {
    const btn=add($("screen-list"),"button",name || "Все разделы · "+rows.length);
    buttons.set(name,btn);
    btn.onclick=()=>{active=name;render();};
  }
  $("screen-kind").onchange=select.onchange=$("screen-search").oninput=render;
  $("browse").hidden=false;
  $("browse").onclick=()=>mode(false,false,true);
  render();
}
setupScreens(screenRows,initialLocale);
