// The page and the Node tests share the same data-only interpreter.
function setupSimulation() {
  const machine = {rules, transitions};
  const states = new Set(transitions.flatMap(t => [t.source, t.target]).filter(Boolean));
  const reducers = rules.filter(r => r.predicate && ["priority","override"].includes(r.kind));
  for (const rule of reducers) states.add(rule.target);
  const title = name => name?.split(".").at(-1) || "Без перехода";
  const history = [];
  const facts = new Map(), params = new Map(), guards = new Map();
  const byKey = new Map(fields.map(f => [f.key, f]));
  const phase = $("phase"), action = $("action");
  const option = (parent, label, value) => { add(parent, "option", label).value = value; };
  const values = m => Object.fromEntries([...m].filter(([,el]) => el.value !== "").map(([k,el]) =>
    [k, el.dataset.bool ? el.value === "true" : el.value]));
  const picked = () => recipes.find(r => r.id === action.value);
  const statusFields = new Set();
  for (const t of transitions) {
    for (const c of constraints(t)) {
      if (c.field !== "machineStatus" && c.op !== "unknown") guards.set(c.field,c);
    }
  }
  function collect(node) {
    if (!Array.isArray(node)) return;
    if (node[0] === "field") statusFields.add(node[1]);
    else node.slice(1).forEach(collect);
  }
  reducers.forEach(r => collect(r.predicate));
  const domains = Object.fromEntries([...statusFields].filter(k=>!guards.has(k))
    .map(k=>[k,byKey.get(k)?.inference?.status?.values || []]));
  for (const f of formulas) for (const k of f.inputs) statusFields.add(k);
  for (const r of recipes) Object.keys(r.when || {}).forEach(k => statusFields.add(k));

  function field(key, inputs, container) {
    const f = byKey.get(key);
    const wrap = add(container,"div");
    const id = container.id + "-" + inputs.size;
    const label = add(wrap, "label", key);
    label.htmlFor = id;
    const bool = inputs === facts && typeof guards.get(key)?.value === "boolean";
    const el = add(wrap, bool ? "select" : "input");
    el.id = id;
    if (bool) {
      el.dataset.bool = "1";
      option(el,"Не задано","");
      option(el,"Да","true");
      option(el,"Нет","false");
    } else {
      el.type = "text";
      el.maxLength = 128;
      el.autocomplete = "off";
      const channel = inputs === params ? "command" : "status";
      const hints = (inputs === params && picked()?.codes) || f?.inference?.[channel]?.values || [];
      const list = add(wrap,"datalist");
      list.id = id + "-choices";
      el.setAttribute("list",list.id);
      for (const v of new Set([...hints.map(String), ...Object.keys(f?.options || {})]))
        option(list,f?.options?.[v] || v,v);
      const limits = f?.range;
      el.placeholder = limits?.min != null ? limits.min+" … "+limits.max :
        list.children.length ? "Значение или свой код" : "Значение";
    }
    inputs.set(key,el);
    el.oninput = () => { $("classified").textContent=""; render(); };
  }
  for (const k of new Set([...guards.keys(), ...statusFields])) field(k,facts,$("facts"));
  if (!facts.size) $("factsGuide").textContent = "Плагин не дал проверяемых условий или формул.";
  $("example").hidden = !facts.size;
  $("classify").hidden = !reducers.length;
  for (const state of states) option(phase,title(state),state);
  if (!states.size) option(phase,"Шаблоны без переходов","");
  phase.disabled = !states.size;
  const initial = recipes.find(r=>r.edge!=null && r.parameters.length>0 && !r.unresolved.length);
  if (initial) phase.value = transitions[initial.edge].source;
  const start = phase.selectedIndex;

  function chooseAction(preferred) {
    const available = recipes.filter(r => r.edge == null || transitions[r.edge]?.source === phase.value);
    action.replaceChildren();
    for (const r of available) {
      const t = transitions[r.edge];
      const detail = t ? title(t.source) + " → " + title(t.target) : r.event;
      const label = join([detail,r.fields.join(", "),r.unresolved.length ? "Частично" : ""]);
      option(action,label,r.id);
    }
    const candidate = available.find(r=>r.id===preferred) ||
      available.find(r=>r.edge!=null && r.fields.length>1) || available[0];
    if (candidate) action.value = candidate.id;
    else option(action,"Нет доступных шаблонов","");
    action.disabled = !candidate;
    $("labSummary").textContent = join(["Переходов из состояния " + available.filter(r=>r.edge!=null).length,
      "Прочих шаблонов " + available.filter(r=>r.edge==null).length]);
    displayParams();
  }

  function displayParams() {
    params.clear();
    $("params").replaceChildren();
    $("alternatives").replaceChildren();
    const r = picked();
    for (const key of r?.parameters || []) field(key,params,$("params"));
    for (const [k,options] of Object.entries(r?.alternatives || {})) {
      add($("alternatives"),"strong",k);
      for (const v of options) add($("alternatives"),"code",
        (v.condition || "Условие неизвестно") + " → " + (v.value == null ? "?" : JSON.stringify(v.value)));
    }
    render();
  }

  function render() {
    const data = values(facts), r = picked();
    $("phaseInfo").replaceChildren();
    add($("phaseInfo"),"strong",title(phase.value));
    add($("phaseInfo"),"small",phase.value || "Граф локальных переходов пока не восстановлен.");
    const inferred = classifySnapshot(machine,data).state;
    if (inferred && inferred !== phase.value) {
      add($("phaseInfo"),"p","Снимок соответствует " + title(inferred) +
        ". Локальный шаг меняет экран и оставляет показания прибора прежними.");
    }
    $("computed").replaceChildren();
    for (const f of formulas) {
      const value = calculate(f.expression,data);
      add($("computed"),"strong",f.name + " = " + (value ?? "—"));
      add($("computed"),"code",expression(f.expression));
    }
    const result = r && preview(machine,r,phase.value,data,values(params));
    $("scope").textContent = !r ? "Нет данных для команды." : r.edge == null ?
      (r.fields.some(k=>k.startsWith("lua.")) ? "Поля lua.* — аргументы кодека. " : "") +
      "Шаблон для исследования. Изменение состояния не моделируется." :
      "Показан локальный шаг плагина. Ответ прибора неизвестен.";
    $("body").textContent = result ? JSON.stringify(result.command,null,2) : "—";
    $("blocks").replaceChildren();
    const errors = {"conditional binding":"Условная ветвь не выбрана",key:"Неизвестный ключ",
      expression:"Динамическое выражение", "unknown field":"Неизвестное поле", "unknown value":"Неизвестное значение"};
    for (const issue of result?.issues || []) add($("blocks"),"li",own(errors,issue)?errors[issue]:issue);
    $("move").disabled = !result?.next;
    $("undo").disabled = !history.length;
    $("logHint").hidden = history.length > 0;
    return result;
  }

  $("move").onclick = () => {
    const result = render();
    if (!result?.next) return;
    history.push({state:phase.value, id:action.value, params:values(params), facts:values(facts)});
    const line = add($("log"),"li",title(phase.value)+" → "+title(result.next));
    for (const step of result.steps)
      add(line,"code",step.state ? "Состояние " + title(step.state) : "Команда " + JSON.stringify(step.command));
    phase.value=result.next;
    $("classified").textContent="";
    chooseAction();
    $("log").scrollTop=$("log").scrollHeight;
  };
  $("undo").onclick = () => {
    const prior=history.pop();
    if (!prior) return;
    $("log").lastElementChild.remove();
    phase.value=prior.state;
    chooseAction(prior.id);
    for (const [k,el] of facts) el.value = prior.facts[k] ?? "";
    for (const [k,el] of params) el.value = prior.params[k] ?? "";
    $("classified").textContent="";
    render();
  };
  function restart() {
    history.length = 0;
    $("log").replaceChildren();
    $("classified").textContent="";
    chooseAction();
  }
  phase.onchange=restart;
  action.onchange=displayParams;
  $("reset").onclick=()=>{
    for (const el of facts.values()) el.value="";
    phase.selectedIndex=start;
    restart();
  };
  $("example").onclick=()=>{
    for (const [k,el] of facts) {
      const g = guards.get(k);
      if (g) el.value = g.op === "is" ? g.value : g.value === "0" ? "1" : "0";
      else el.value = "0";
    }
    for (const [k,el] of params) {
      const hints=byKey.get(k)?.inference?.command?.values || [];
      el.value = picked()?.codes?.[0] ?? hints[0] ?? "1";
    }
    const match = exampleSnapshot(machine,phase.value,values(facts),domains);
    if (match) for (const k of Object.keys(domains)) facts.get(k).value=match[k];
    $("classified").textContent = reducers.length && !match ?
      "Пример задан вручную. Подобрать показания для этого состояния не удалось." :
      "Подставлены синтетические значения для проверки.";
    render();
  };
  $("classify").onclick = () => {
    const match = classifySnapshot(machine,values(facts));
    if (match.state && states.has(match.state)) {
      phase.value=match.state;
      restart();
      $("classified").textContent="По правилам плагина получено " + title(match.state);
    } else $("classified").textContent=match.missing ? "Нужно уточнить " + match.missing : "Совпадений нет";
  };
  $("simulate").onclick=()=>mode(false,true);
  restart();
}
setupSimulation();
