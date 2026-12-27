/** The same inspector accepts a local report or an admin-scoped HA connection.
 * Imported files are presentation data only. Installations use fresh backend fields.
 */
import { LitElement, html, css, nothing } from "./vendor/lit.js";
import "./components/holabrain-episode.js";

const historyRoles = new Set(["wash_stage","washing_phase","cycle_phase","phase","stage",
  "machine_status","operating_state","cycle_state","power","program","temperature",
  "current_temperature","remaining_time","door","door_lock","child_lock","running","fault",
  "paused","preheating","error","oven_fault"]);
const matches = (a,b) => a && b && ["type","model","subtype","protocol"].every(k=>a[k]===b[k]);
const describe = device => [device.type,device.model,device.subtype,device.protocol]
  .filter(v=>v!=null).join(" · ");
const own = (o,k) => Object.hasOwn(o,k);
const noticeKey = "holabrain.lab.alpha.v1";
const terms = new Map(Object.entries({
  reading:"Показание",control:"Управление",builtin:"Встроено",codec:"Кодек",
  unobserved:"Нет наблюдений",excluded:"Исключено",no_model:"Нет модели",
  command_only:"Команда",conflict:"Противоречие",observed:"Наблюдение",
  automatic:"Автоматически",managed:"Лаборатория",file:"Из файла",
  revision:"Версии",family:"Модели",
  fields:"Поля",commands:"Команды",configuration:"Настройки",screens:"Экраны",
  programs:"Программы",features:"Возможности",
}));

function download(name,data){
  const href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  const link=document.createElement("a");
  link.href=href; link.download=name; link.click();
  setTimeout(()=>URL.revokeObjectURL(href),3000);
}

/** HA history is optional. Refuse ambiguous twins and strip registry IDs/attributes. */
export async function historySeries(hass,entry,target){
  const registry=Object.entries(hass.entities||{}).filter(([id,e])=>e.platform==="holabrain" &&
    e.config_entry_id===entry && e.device_id && !e.disabled_by && !e.hidden_by && !e.hidden && hass.states[id]);
  const ids=new Set(registry.filter(([id])=>matches(hass.states[id].attributes.holabrain_profile,
    target.device)).map(([,e])=>e.device_id));
  if(target.count!==1 || ids.size!==1) throw Error("Select one appliance with a known profile");
  const names=new Map(), reserved=new Set();
  for(const [id,e] of registry){
    if(!ids.has(e.device_id))continue;
    const a=hass.states[id].attributes;
    const key=a.holabrain_field,role=a.holabrain_role;
    if(key && (!own(target.fields,key)||!matches(a.holabrain_profile,target.device)))continue;
    if(!key && !historyRoles.has(role))continue;
    if(reserved.has(key||role))throw Error("Ambiguous history field");
    reserved.add(key||role); names.set(id,key||role);
  }
  if(!names.size)throw Error("No matching entity history");
  const start=new Date(Date.now()-86400000).toISOString();
  const series=Object.create(null),keys=[...names.keys()];
  for(let i=0;i<keys.length;i+=20){
    const chunk=keys.slice(i,i+20);
    const query=new URLSearchParams({filter_entity_id:chunk.join(","),no_attributes:"1"});
    const groups=await hass.callApi("GET","history/period/"+start+"?"+query);
    for(const rows of groups){
      const id=rows[0]?.entity_id;
      if(!chunk.includes(id))continue;
      const observed=!!hass.states[id].attributes.holabrain_field;
      const clean=rows.filter(s=>s.entity_id===id && s.last_changed &&
        typeof s.state==="string" && (observed?/^(?:-?\d{1,10}(?:\.\d{1,6})?|unknown|unavailable|on|off|true|false)$/i:
          /^[A-Za-z0-9_+.-]{1,48}$/).test(s.state))
        .map(s=>[s.last_changed,s.state]);
      if(clean.length)series[names.get(id)]=clean;
    }
  }
  if(!Object.keys(series).length)throw Error("No history in the last 24 hours");
  return {device:target.device,series};
}

function reviewFile(data){
  if(data?.format!=="holabrain.lab/v1" || !data.device || !data.fields ||
    typeof data.fields!=="object" || Object.keys(data.fields).length>4096 ||
    !Array.isArray(data.comparisons) || !Array.isArray(data.actions?.actions) ||
    !Array.isArray(data.advice?.hypotheses))throw Error("Invalid laboratory report");
  return data;
}

class Laboratory extends LitElement {
  static properties={
    hass:{attribute:false},entry:{attribute:false},reports:{attribute:false},
    targets:{state:true},index:{state:true},pending:{state:true},message:{state:true},
    draft:{state:true},automatic:{state:true},preview:{state:true},confirm:{state:true},
    report:{state:true},page:{state:true},query:{state:true},notice:{state:true},
  };

  static styles=css`
    :host{display:block;color:var(--primary-text-color,inherit);--paper:var(--card-background-color,#fff);
      --line:var(--divider-color,#d7e3e5);--muted:var(--secondary-text-color,#50666d);
      --sea:var(--primary-color,#00766c);--tint:color-mix(in srgb,var(--paper),#188e86 8%);
      overflow-wrap:anywhere;line-height:1.45;container-type:inline-size}
    *{box-sizing:border-box;min-width:0}
    h2,h3,p{margin:0} h2{font-size:21px;letter-spacing:-.5px}h3{font-size:16px}
    small,.sub{color:var(--muted);font-size:13px}
    section,details{border:1px solid var(--line);border-radius:15px;background:var(--paper);
      padding:18px;margin-block:12px}
    .bar,.actions,nav,.stats{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
    .bar{justify-content:space-between}.bar>div{flex:1 1 200px}
    select,button,input{max-width:100%;border:1px solid var(--line);border-radius:9px;
      background:var(--paper);color:inherit;font:inherit;min-height:40px;padding:8px 12px}
    select{max-width:min(100%,380px)}
    button,summary{cursor:pointer;font-weight:550}
    button:hover:enabled,nav button[aria-pressed=true]{background:var(--tint);border-color:var(--sea)}
    button:disabled{opacity:.55;cursor:default}
    button.primary{background:#007267;color:white;border-color:#007267}
    button.primary:hover:enabled{background:#005e53}
    :focus-visible{outline:2px solid var(--sea);outline-offset:3px}
    .stats{background:#123d47;color:#f5ffff;gap:18px;padding:18px 22px;border:0}
    .stats div{flex:1 1 105px}.stats b{font-size:24px;display:block;font-variant-numeric:tabular-nums}
    .stats small{color:#c3e4e6}
    nav{margin:14px 0;gap:6px}nav button{font-size:14px}
    .row{display:grid;align-items:center;gap:12px;padding:12px 0;
      grid-template-columns:minmax(0,1.3fr) minmax(0,1fr) minmax(60px,.6fr);border-bottom:1px solid var(--line)}
    .row:last-child{border:0}.row input[type=text]{width:100%}
    .row b{text-align:end;font-variant-numeric:tabular-nums}
    label{display:flex;align-items:center;gap:10px;cursor:pointer}
    input[type=checkbox]{width:19px;height:19px;min-height:0;accent-color:var(--sea);flex:none}
    code{font:13px ui-monospace,monospace}
    .actions{margin-top:14px}.pad{margin-top:10px}
    .hint{border-inline-start:4px solid var(--sea);background:var(--tint);padding:13px;margin:12px 0}
    .error{border-color:var(--error-color,#b24326)}
    .alpha{display:inline-block;vertical-align:middle;border-radius:5px;background:#ffdf91;color:#5f3900;
      font:700 11px/1.5 system-ui;letter-spacing:.04em;text-transform:uppercase;padding:2px 7px}
    .notice{border-color:#d58b04;background:color-mix(in srgb,var(--paper),#ffb300 8%)}
    .notice p{max-width:76ch;margin-top:4px}
    .notice a{color:inherit;text-underline-offset:3px}
    .notice .actions{gap:20px;margin-top:8px;font-size:14px}
    .notice button{min-height:36px;padding:5px 14px}
    .guide{max-width:85ch;line-height:1.55}
    #report-help{padding:0;border:none;margin-bottom:0}
    #report-help summary{color:var(--primary-text-color,inherit)}
    #report-help p{margin-top:5px}
    .scroll{max-height:56vh;overflow:auto;padding-right:6px}
    .entry{padding:12px 0;border-bottom:1px solid var(--line)}
    .entry:last-child{border:0}
    pre{white-space:pre-wrap;max-height:260px;overflow:auto;font-size:13px}
    @container(max-width:620px){
      section,details{padding:13px}.row{grid-template-columns:1fr auto;gap:7px}
      .row input[type=text],.row .sub{grid-column:1/-1;grid-row:2}
      select{width:100%}.stats{padding:14px;gap:10px}.stats b{font-size:21px}
      .actions button{flex:1 1 120px}.scroll{max-height:none}
    }
  `;

  constructor(){
    super();this.targets=[];this.index=0;this.draft={};this.epoch=0;this.page="fields";
    this.pending=false;this.query="";this.message="";this.notice=true;
    try{this.notice=localStorage.getItem(noticeKey)!=="1"}catch{/* Storage may be disabled. */}
  }
  get offline(){return Array.isArray(this.reports) && !this.hass}
  get target(){return this.offline?this.reports[this.index]:this.targets[this.index]}
  get data(){return this.offline?this.target:this.report}
  get ru(){return this.offline || this.hass?.language?.startsWith("ru")}
  t(ru,en){return this.ru?ru:en}
  term(key){return this.ru?terms.get(key)||key:key}
  origin(item,mode){
    if(item.origin==="rules")return this.t("Правила","Rules");
    if(item.origin==="model" && mode==="import")return this.t("Импортировано","Imported");
    if(item.origin==="model" && mode==="model")return this.t("Ответ модели","Model response");
    return this.t("Источник неизвестен","Unknown source");
  }
  alphaNotice(){
    if(this.offline || !this.notice)return nothing;
    const t=this.t.bind(this);
    return html`<aside class="hint notice" id="lab-notice">
      <strong>${t("Экспериментальные функции","Experimental features")}</strong>
      <p>${t("Названия и назначение полей могут быть неточными. Проверьте выбранные датчики перед применением. Настройки действуют на все приборы этой модели в аккаунте.",
        "Field labels and meanings may be inaccurate. Review the selected sensors before applying changes. Settings affect all matching appliances on this account.")}</p>
      <div class="actions">
        <button id="dismiss-alpha" @click=${()=>{
          this.notice=false;
          try{localStorage.setItem(noticeKey,"1")}catch{/* Dismiss for this view only. */}
        }}>${t("Понятно","Got it")}</button>
        <a href="https://github.com/dzerik/holabrain-ha#device-laboratory-alpha"
          target="_blank" rel="noopener noreferrer">${t("Подробнее","Learn more")}</a>
      </div>
    </aside>`;
  }
  updated(changed){
    if(changed.has("entry") && !this.offline)this.refresh();
    if(changed.has("reports") && this.offline)this.select(0);
  }
  disconnectedCallback(){super.disconnectedCallback();this.epoch++}
  select(index){
    this.epoch++;
    this.index=index;this.report=null;this.preview=null;this.confirm=null;this.message="";
    this.page="fields";this.query="";this.pending=false;
    this.draft={...this.target?.selected};this.automatic=!!this.target?.automatic;
    if(!this.offline && this.target){
      const {target,revision}=this.target;
      this.attempt(()=>this.request("report",{target,revision}),result=>{
        if(result.report && matches(result.report.device,this.target.device)){
          this.report=reviewFile(result.report);
          if(this.report.history)this.page="history";
        }
      });
    }else if(this.offline && this.data?.history)this.page="history";
  }
  async attempt(operation,accept){
    const id=++this.epoch;
    this.pending=true;this.message="";
    try{
      const data=await operation();
      if(id===this.epoch && this.isConnected)accept(data);
    }catch(error){
      if(id===this.epoch)this.message=error?.message || String(error);
    }finally{if(id===this.epoch)this.pending=false}
  }
  request(action,extra={}){
    if(!this.hass?.user?.is_admin || !this.entry)throw Error("Administrator required");
    return this.hass.callWS({type:"holabrain/laboratory",action,...extra});
  }
  refresh(keep){
    this.targets=[];this.select(0);
    if(!this.entry || !this.hass?.user?.is_admin)return;
    const account=this.entry+".";
    this.attempt(()=>this.request("list"),result=>{
      this.targets=result.targets.filter(row=>row.target.startsWith(account));
      this.select(Math.max(0,this.targets.findIndex(t=>t.target===keep)));
    });
  }
  edit(fields){
    this.draft=fields;this.confirm=null;this.preview=null;
  }
  save(action){
    const {target,revision}=this.target;
    const payload={target,revision};
    if(action!=="rollback")Object.assign(payload,{fields:this.draft,automatic:this.automatic});
    this.confirm=null;
    this.attempt(()=>this.request(action,payload),result=>{
      if(action==="preview")this.preview=result.card;
      else this.refresh(target);
    });
  }
  importFile(file){
    if(!file)return;
    this.attempt(async()=>{
      if(file.size>8*1024*1024)throw Error("8 MB limit");
      const data=reviewFile(JSON.parse(await file.text()));
      if(!matches(data.device,this.target.device))throw Error(this.t("Другая модель или протокол","Device scope mismatch"));
      return data;
    },result=>{this.report=result;this.page=result.history?"history":"fields"});
  }
  history(){
    this.attempt(()=>historySeries(this.hass,this.entry,this.target),
      result=>download(result.device.model+"-history.json",result));
  }
  render(){
    if(!this.offline && !this.hass?.user?.is_admin)return nothing;
    const t=this.t.bind(this),list=this.offline?this.reports:this.targets;
    const target=this.target,d=this.data,rows=Object.entries(d?.fields||target?.fields||{});
    const tabs=[["fields",t("Поля","Fields")]];
    if(d){
      if(d.history)tabs.push(["history",t("Циклы","Cycles")]);
      tabs.push(["actions",t("Команды","Actions")],["advice",t("Гипотезы","Hypotheses")],
        ["compare",t("Сравнение","Compare")]);
    }
    if(!this.offline)tabs.push(["install",t("Настроить профиль","Configure profile")]);
    return html`
      <section><div class="bar"><div><h2>${t("Лаборатория устройств","Appliance laboratory")} <span class="alpha">Alpha</span></h2>
      <small>${t("Наблюдения, источники и проверка профиля","Observations, sources and profile review")}</small></div>
      ${list.length?html`<select id="target" aria-label=${t("Модель","Model")} ?disabled=${this.pending}
        @change=${e=>this.select(Number(e.target.value))}>
        ${list.map((r,i)=>html`<option value=${i} .selected=${i===this.index}>
          ${r.name||r.device.type} · ${r.device.model||"—"} ${r.device.subtype||""}
          ${r.device.protocol==null?"":" · P"+r.device.protocol}
        </option>`)}</select>`:nothing}</div>
      ${this.alphaNotice()}
      ${this.offline?nothing:html`<div class="actions">
        <button ?disabled=${this.pending} @click=${()=>this.refresh(target?.target)}>${t("Обновить","Refresh")}</button>
        ${target?html`<button ?disabled=${this.pending} @click=${()=>this.shadowRoot.querySelector("#file").click()}>
          ${t("Открыть отчёт","Open report")}</button>
          <input hidden id="file" type="file" accept=".json" @change=${e=>{
            this.importFile(e.target.files[0]);e.target.value="";
          }}>
          <button ?disabled=${this.pending||target.count!==1} @click=${this.history}>
            ${t("История за сутки · JSON","24h history · JSON")}</button>`:nothing}
        </div>
        ${target && !d && !this.pending?html`<details id="report-help" class="guide sub pad">
          <summary>${t("Как открыть циклы, команды и гипотезы?","How do I view cycles, commands and hypotheses?")}</summary>
          <p>${t("Для настройки датчиков отчёт не нужен. Для анализа и сравнения откройте JSON из папки laboratory, созданный генератором на компьютере. Для просмотра циклов включите в сборку историю HA.",
          "You can configure sensors now. For analysis and comparisons, open a JSON report from the laboratory folder generated on your computer. Include HA history in the report to replay cycles.")}</p>
        </details>`:nothing}`}
      </section>
      ${this.message?html`<div role="alert" class="hint error">${this.message}</div>`:nothing}
      ${this.pending?html`<p role="status">${t("Загрузка…","Loading…")}</p>`:nothing}
      ${!target?this.pending?nothing:html`<section id="no-target">
        <h3>${t("Нет подходящих моделей","No matching devices")}</h3>
        <p class="guide sub pad">${t("Выберите аккаунт и выполните «Поиск устройств». Для профиля нужен код модели из восьми латинских букв или цифр. Если его нет, проверьте данные прибора в диагностике.",
          "Choose an account and scan for devices. Profiles require an eight-character model code using letters A–Z or digits. Check the device diagnostics if the code is missing.")}</p>
      </section>`:html`
      <section class="stats">
        <div><small>${t("Полей","Fields")}</small><b>${rows.length}</b></div>
        ${d?html`<div><small>${t("Состояний в графе","Graph states")}</small><b>${d.graph?.states||0}</b></div>
          <div><small>${t("Составных команд","Composite actions")}</small><b>${d.actions.totals.composite}</b></div>
          <div><small>${t("Проверенных команд","Verified controls")}</small><b>${d.actions.totals.controls}</b></div>`:
          html`<div><small>${t("Датчиков профиля","Profile sensors")}</small><b>${rows.filter(([,v])=>v.source!=="observed").length}</b></div>
          <div><small>${t("Приборов","Appliances")}</small><b>${target.count}</b></div>`}
      </section>
      ${d?.warnings?.length?html`<details><summary>${t("Замечания к профилю","Profile warnings")} · ${d.warnings.length}</summary>
        ${d.warnings.map(w=>html`<p class="pad">${w}</p>`)}</details>`:nothing}
      <nav>${tabs.map(([k,label])=>html`<button id=${"tab-"+k} ?disabled=${this.pending}
        aria-pressed=${String(this.page===k)} @click=${()=>{this.page=k;this.confirm=null;this.query=""}}>${label}</button>`)}</nav>
      ${this.page==="install"?this.install():this.review(rows,d)}
      ${this.offline&&d.preview&&/^[\w.-]+\.html$/.test(d.preview)?html`<p><a href=${"cards/"+d.preview}>
        ${t("Открыть симулятор карточки","Open card simulator")}</a></p>`:nothing}`}`;
  }

  review(rows,d){
    const t=this.t.bind(this);
    if(this.page==="history")return html`<holabrain-episode .history=${d.history}
      .language=${this.ru?"ru":"en"}></holabrain-episode>`;
    if(this.page==="compare")return html`<section><h3>${t("Изменения относительно другого профиля","Changes from another profile")}</h3>
      ${!d.comparisons.length?html`<p class="sub">${t("Добавьте --compare с профилем той же категории.","Use --compare with a same-type profile.")}</p>`:nothing}
      ${d.comparisons.map(c=>html`<details><summary>${describe(c.before)} · ${this.term(c.kind)}</summary>
        ${Object.entries(c).filter(([,v])=>v?.added).map(([k,v])=>html`<div class="entry"><b>${this.term(k)}</b>
          ${v.added.length?html`<p>+ ${v.added.join(", ")}</p>`:nothing}
          ${v.removed.length?html`<p>− ${v.removed.join(", ")}</p>`:nothing}
          ${Object.entries(v.changed||{}).map(([key,fields])=>html`<p>${key} · ${fields.join(", ")}</p>`)}
          ${!v.added.length&&!v.removed.length&&!Object.keys(v.changed||{}).length?" —":nothing}
        </div>`)}
        <p class="sub">${[c.artifacts_changed&&t("Файлы изменились","Files changed"),
          c.behavior_changed&&t("Граф изменился","Graph changed"),
          c.recipes_changed&&t("Команды изменились","Commands changed")].filter(Boolean).join(" · ")}</p>
      </details>`)}</section>`;
    if(this.page==="advice")return html`<section><h3>${t("Гипотезы для проверки","Review suggestions")}</h3>
      <p class="sub">${t("Предложения не меняют профиль или команды.","Suggestions cannot change controls or profiles.")}</p>
      <input class="pad" type="search" placeholder=${t("Найти гипотезу","Find suggestion")} .value=${this.query}
        @input=${e=>this.query=e.target.value}>
      ${d.advice.hypotheses.length?d.advice.hypotheses.filter(h=>
        (h.text+" "+h.fields.join(" ")).toLowerCase().includes(this.query.toLowerCase()))
        .sort((a,b)=>Number(b.origin==="model")-Number(a.origin==="model")).map(h=>html`<div class="entry">
        <b>${h.fields.join(", ")}</b> · ${this.origin(h,d.advice.mode)}<p>${h.text}</p><small>${h.sources.join(" · ")}</small></div>`):
        html`<p class="pad">${t("Нет предложений","No suggestions")}</p>`}</section>`;
    if(this.page==="actions")return html`<section><h3>${t("Проверка команд","Command review")}</h3>
      <p class="sub">${t("Сценариев пройдено","Scenarios passed")} ${d.actions.totals.passed} / ${d.actions.totals.scenarios}</p>
      ${d.graph?.edges?.length?html`<details><summary>${t("Переходы плагина","Plugin transitions")} · ${d.graph.edges.length}</summary>
        <p class="sub pad">${t("Переходы интерфейса. Реальные этапы доступны в записи цикла.",
          "UI transitions. The recorded cycle shows the observed appliance stages.")}</p>
        ${d.graph.edges.map(edge=>html`<div class="row"><code>${edge.source}</code>
          <div class="sub">${edge.event} ${edge.guarded?t(" · с условием"," · guarded"):""}</div>
          <code>${edge.target}</code></div>`)}
      </details>`:nothing}
      ${d.actions.actions.map(a=>html`<div class="row"><div><b>${a.id}</b><br><code>${a.keys.join(", ")}</code></div>
        <div class="sub">${t("Условия","Guards")} · ${a.guards.join(", ")||"—"}<br>
        ${t("Параметры","Parameters")} · ${a.parameters}</div>
        <b>${a.mode==="verified"?t("Проверено","Verified"):t("Симуляция","Simulation")}</b>
      </div>`)}</section>`;
    if(!rows.length)return html`<section id="no-fields"><h3>${t("Нет дополнительных полей","No additional fields")}</h3>
      <p class="guide sub pad">${d?t("В отчёте нет описаний полей.","This report contains no field descriptions."):
        t("Здесь появляются дополнительные числовые показания. Проверьте связь с прибором и нажмите «Обновить» после изменения состояния. Штатные датчики уже доступны в HA.",
        "Additional numeric readings appear here. Check the appliance connection and refresh after a state change. Built-in sensors are shown in HA.")}</p>
    </section>`;
    const search=this.query.toLowerCase();
    return html`<section><div class="bar"><h3>${t("Словарь полей","Field dictionary")}</h3>
      <input type="search" placeholder=${t("Поиск по ключу","Find field")} .value=${this.query}
        @input=${e=>this.query=e.target.value}></div>
      <div class="scroll">${rows.filter(([k,v])=>(k+" "+(v.name||"")).toLowerCase().includes(search))
        .map(([k,v])=>html`<div class="row"><div><code>${k}</code><br><small>${v.name===k?"":v.name}</small></div>
          <div class="sub">${v.sources?.join(" · ")||this.term(v.source)}
            ${d?.history?.fields?.[k]?html`<br>${t("Измерений","Samples")} · ${d.history.fields[k].samples}
              <br>${t("Изменений","Changes")} · ${d.history.fields[k].changes}`:nothing}
            ${d && !this.offline && own(this.target.fields,k)?html`<br>${t("Сейчас","Now")} ·
              ${String(this.target.fields[k].value??"—")}`:nothing}
          </div><b>${d?this.term(v.decision):String(v.value??"—")}</b></div>`)}</div>
      ${d?.card?html`<details><summary>${t("Конфигурация Lovelace","Lovelace configuration")}</summary>
        <pre>${JSON.stringify(d.card,null,2)}</pre></details>`:nothing}</section>`;
  }

  install(){
    const target=this.target,t=this.t.bind(this);
    const entries={...target.fields};
    for(const [k,name] of Object.entries(target.selected))if(!own(entries,k))entries[k]={name,source:"managed"};
    return html`<section>
      <h3>${t("Показания без управления","Read-only sensors")}</h3>
      <p class="sub">${t("Для всех приборов этой модели в выбранном аккаунте. Файлы профилей сохраняются.",
        "Applies to matching appliances on this account. Existing profile files are preserved.")}</p>
      <label class="hint"><input id="auto" type="checkbox" ?disabled=${this.pending}
        .checked=${this.automatic} @change=${e=>{this.automatic=e.target.checked;this.edit(this.draft)}}>
        ${t("Автоматически добавлять числовые датчики всех моделей этого аккаунта, включая новые приборы",
        "Auto-add numeric readings for every model on this account, including new appliances")}</label>
      <p class="sub">${t("Отметьте датчики для установки или переименования. Снимите отметку, чтобы отменить своё изменение.",
        "Select sensors to install or rename. Uncheck to remove an override.")}</p>
      <div class="scroll">${Object.entries(entries).map(([k,v])=>html`<div class="row">
        <label><input data-key=${k} type="checkbox" .checked=${own(this.draft,k)} ?disabled=${this.pending}
          @change=${e=>{
            const next={...this.draft};
            if(e.target.checked)next[k]=v.name;else delete next[k];
            this.edit(next);
          }}><code>${k}</code></label>
        <input data-label=${k} type="text" maxlength="128" aria-label=${k} .value=${this.draft[k]??v.name}
          ?disabled=${this.pending||!own(this.draft,k)} @input=${e=>this.edit({...this.draft,[k]:e.target.value})}>
        <b>${String(v.value??"—")}</b>
      </div>`)}</div>
      <div class="actions">
        <button id="preview" ?disabled=${this.pending} @click=${()=>this.save("preview")}>${t("Проверить","Preview")}</button>
        ${target.rollback?html`<button id="rollback" ?disabled=${this.pending} @click=${()=>this.confirm="rollback"}>
          ${t("Откатить последнее изменение аккаунта","Undo last account change")}</button>`:nothing}
      </div>
      ${this.preview?html`<details open><summary>${t("Предварительный просмотр","Preview")} ·
        ${Object.keys(this.preview.profile.fields).length}</summary><pre>${JSON.stringify(this.preview,null,2)}</pre>
        <button class="primary" id="apply" ?disabled=${this.pending} @click=${()=>this.confirm="apply"}>
          ${t("Применить","Apply")}</button></details>`:nothing}
      ${this.confirm?html`<div class="hint" role="alert">
        <b>${this.confirm==="apply"?t("Применить настройки?","Apply changes?"):
          t("Вернуть предыдущие настройки аккаунта?","Restore previous account settings?")}</b>
        <p>${t("Интеграция для этого аккаунта переподключится.","This account will reconnect.")}</p>
        <div class="actions"><button id="confirm" class="primary" ?disabled=${this.pending}
          @click=${()=>this.save(this.confirm)}>${t("Подтвердить","Confirm")}</button>
          <button @click=${()=>this.confirm=null}>${t("Отмена","Cancel")}</button></div></div>`:nothing}
      </section>`;
  }
}

if(!customElements.get("holabrain-laboratory"))customElements.define("holabrain-laboratory",Laboratory);
