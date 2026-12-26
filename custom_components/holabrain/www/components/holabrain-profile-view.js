/** The same data-only card is mounted by Lovelace and the offline example. */
import { LitElement, html, css, nothing, svg } from "../vendor/lit.js";
import { bindProfile, profileSections, requestFor } from "./profile-layout.js";
import { confirmedStages } from "./dishwasher-cycle.js";

const TEXT = {
  en: {
    ambiguous:"Several appliances match. Select one in the card editor.",
    missing:"No matching appliance. Check the installed profile and integration version.",
    offline:"Offline", online:"Online", running:"Running", standby:"Ready", pause:"Pause",
    paused:"Paused", resume:"Resume", finished:"Finished", start:"Start", off:"Off", on:"On",
    power_on:"Turn on", power_off:"Turn off", delay:"Delayed start", fault:"Fault",
    cooking:"Cooking", cook_complete:"Finished", heating:"Heating", keep_warm:"Keeping warm",
    readings:"Readings", left:"Remaining", open:"Open controls", send:"Sending…", accepted:"Awaiting status",
    failed:"Command failed", unconfirmed:"Change not confirmed", door_open:"Door open",
    child_lock:"Child lock", appliance_off:"Power is off", appliance_fault:"Appliance fault",
    blocked:"Unavailable in this state", choose:"Choose", apply:"Apply", settings:"Settings",
    fields:"Profile fields",
    other:"Other", cycle:"Cycle settings", cookingSettings:"Cooking settings",
    temperature:"Current temperature", target:"Target", brightness:"Brightness",
    humidity:"Humidity", stage:"Stage", of:"of",
    fieldHint:"Tap a field for its history. A reported value alone does not confirm feature support.",
  },
  ru: {
    ambiguous:"Подходят несколько приборов. Выберите один в редакторе карточки.",
    missing:"Прибор не найден. Проверьте установленный профиль и версию интеграции.",
    offline:"Нет связи", online:"На связи", running:"В работе", standby:"Готово к запуску", pause:"Пауза",
    paused:"Приостановлено", resume:"Продолжить", finished:"Завершено", start:"Старт", off:"Выключено",
    on:"Включено", power_on:"Включить", power_off:"Выключить", delay:"Отложенный старт", fault:"Ошибка",
    cooking:"Приготовление", cook_complete:"Готово", heating:"Нагрев", keep_warm:"Поддержание тепла",
    readings:"Показания", left:"Осталось", open:"Управление", send:"Отправка…", accepted:"Ожидаем статус",
    failed:"Ошибка команды", unconfirmed:"Изменение не подтверждено", door_open:"Дверца открыта",
    child_lock:"Блокировка от детей", appliance_off:"Питание выключено", appliance_fault:"Ошибка прибора",
    blocked:"Недоступно в этом состоянии", choose:"Выбрать", apply:"Применить", settings:"Настройки",
    fields:"Поля профиля",
    other:"Другие", cycle:"Параметры цикла", cookingSettings:"Параметры приготовления",
    temperature:"Температура сейчас", target:"Целевая", brightness:"Яркость",
    humidity:"Влажность", stage:"Этап", of:"из",
    fieldHint:"Нажмите на поле, чтобы открыть историю. Значение в отчёте ещё не подтверждает поддержку функции.",
  },
};

// Display hints only. These names do not establish units, enum meanings or write access.
const PROFILE_LABELS = {
  ru: {
    "0xE1": {
      UV:"УФ (код)", cleanWaterWash:"Мойка чистой водой", diyWash:"Пользовательская мойка",
      drawer:"Ящик", dry:"Сушка", humidity:"Влажность", inlet:"Подача воды",
      orderCountDown:"Обратный отсчёт отсрочки", orderTime:"Время отсрочки",
      rinseTemp:"Температура ополаскивания", storage:"Хранение",
      storageRemainTime:"Остаток времени хранения", storageTime:"Время хранения",
      storagestate:"Состояние хранения", stov:"Код STOV", stovStatus:"Состояние STOV",
      stovTime:"Время STOV", strength:"Интенсивность", voiceType:"Тип звука",
      washTemp:"Температура мойки", waterLevel:"Уровень воды", waterState:"Состояние воды",
    },
  },
};

function illustration(type) {
  const panel = svg`<rect x="14" y="9" width="68" height="78" rx="8"/>
    <path d="M14 26H82 M23 18H33 M54 18H62 M71 18h1"/>`;
  const washer = svg`${panel}<circle cx="48" cy="55" r="22"/><circle cx="48" cy="55" r="17"/>
    <path class="drum" d="M33 59q7-9 15-3t16-2 M42 40l2 5 M60 65l-4-3 M33 61l4-2"/>`;
  const dishes = svg`${panel}<rect x="21" y="33" width="54" height="46" rx="3"/>
    <path d="M26 65h44l-3 7H29z M31 65v-9q0-9 6-9t6 9v9 M49 64l-4-11 M55 64l-4-11 M62 64v-8l-4-7h9l-4 7"/>
    <path class="spray" d="M29 39l-2 4 M39 39v3 M49 39l1 5 M58 39v3 M66 39l2 5"/>`;
  const oven = svg`${panel}<rect x="22" y="34" width="52" height="42" rx="4"/>
    <path d="M30 41h36 M31 68h34 M38 61q-4-4 0-10 M48 61q-4-4 0-10 M58 61q-4-4 0-10"/>`;
  const icons = {
    "0xE1": dishes, "0xDB":washer, "0xB1":oven,
    "0x13":svg`<path d="M40 69C38 57 25 52 25 36a23 23 0 1 1 46 0C71 52 58 57 56 69zM41 76h14m-11 7h8M48 69V44l-7-8m7 8 7-8"/>`,
    "0xAC":svg`<rect x="6" y="18" width="84" height="37" rx="7"/><path d="M14 54v-9h68v9M68 28h10M30 64q0 12-10 12m28-12v17m18-17q0 12 10 12"/>`,
    "0xE2":svg`<rect x="22" y="8" width="52" height="71" rx="13"/><path d="M37 79v10m22-10v10M48 22q-23 27 0 30 23-3 0-30zM42 67h12"/>`,
  };
  return svg`<svg viewBox="0 0 96 96" fill="none" stroke="currentColor" stroke-width="2.5"
    stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
    ${icons[type] || svg`<rect x="17" y="12" width="62" height="72" rx="10"/>
      <circle cx="48" cy="44" r="17"/><path d="M48 23v17m-9 30h18"/>`}
  </svg>`;
}

class ProfileView extends LitElement {
  static properties = {
    hass:{attribute:false}, devices:{attribute:false}, selected:{attribute:false},
    profile:{attribute:false}, busy:{state:true}, error:{state:true},
  };

  static styles = css`
    :host {
      display:block; container-type:inline-size;
      --ink:var(--primary-text-color,#18363f); --muted:var(--secondary-text-color,#536d77);
      --paper:var(--ha-card-background,var(--card-background-color,#fff));
      --line:var(--divider-color,#dce5e7); --tint:color-mix(in srgb,#139a91 9%,var(--paper));
      --accent:var(--primary-color,#00746e); color:var(--ink); font:inherit;
    }
    * {box-sizing:border-box; min-width:0}
    article {background:var(--paper);border:1px solid var(--line);border-radius:var(--ha-card-border-radius,19px);
      overflow:hidden;box-shadow:var(--ha-card-box-shadow,none);font-size:15px;line-height:1.35;overflow-wrap:anywhere}
    header {padding:18px 20px 16px;display:flex;align-items:center;gap:12px}
    header div,.hero div:first-of-type {flex:1}
    h2 {margin:0;font-size:18px;line-height:1.22;letter-spacing:-.3px}
    h3 {margin:0 0 6px;font-size:14px;font-weight:600;line-height:1.4}
    .group + .group {margin-top:16px}
    .group + .group h3 {border-top:1px solid var(--line);padding-top:12px}
    .fields .group + .group h3 {border:0;padding:0}
    small {display:block;font-size:13px;color:var(--muted);margin-top:4px}
    .hero {display:flex;gap:15px;align-items:center;padding:18px 20px;background:#113b45;color:#f5ffff}
    .hero svg {flex:none;width:70px;color:#90ead7}
    .hero strong {display:block;font-size:22px;letter-spacing:-.45px;line-height:1.18}
    .hero small {color:#b4d7da}
    .hero .time {text-align:right;font-variant-numeric:tabular-nums}
    .metrics {display:flex;flex-wrap:wrap;gap:12px;background:var(--tint);
      margin:0;padding:12px 20px;font-variant-numeric:tabular-nums}
    .metrics div {flex:1 1 92px}
    .metrics dt {color:var(--muted);font-size:13px}
    .metrics dd {margin:3px 0 0;font-weight:550;font-size:18px}
    .rail {display:flex;gap:4px;padding:0 20px 14px;background:#113b45}
    .rail span {flex:1;background:#385d65;height:5px;border-radius:4px}
    .rail .done {background:#80cdbd}
    .rail [aria-current=step] {background:white}
    .time b {font-weight:550;font-size:21px}
    .time small {margin:0 0 3px}
    .active .drum {transform-origin:48px 55px;animation:rotate 6s linear infinite}
    .active .spray {animation:water 1.6s ease infinite}
    @keyframes rotate {to {transform:rotate(360deg)}}
    @keyframes water {0%,100% {opacity:.25} 50% {opacity:1;transform:translateY(3px)}}
    @media(prefers-reduced-motion:reduce){* {animation:none!important}}
    nav,.notice,section,summary,.grid {padding:14px 20px}
    nav {display:flex;gap:10px;flex-wrap:wrap}
    nav button {flex:1 1 100px}
    button,input,select {font:inherit;border:1px solid var(--line);border-radius:11px;color:inherit;background:var(--paper);
      padding:8px 12px;min-height:40px;max-width:100%}
    button,select,summary {cursor:pointer}
    button,summary {font-weight:550}
    :focus-visible {outline:3px solid var(--accent);outline-offset:2px}
    button:hover:enabled,summary:hover {background:var(--tint)}
    button.primary {background:#00746e;color:white;border-color:transparent}
    button.primary:hover:enabled {background:#005e5c}
    button:disabled,input:disabled,select:disabled {opacity:.5;cursor:default}
    input:disabled,select:disabled {opacity:1;color:var(--muted);-webkit-text-fill-color:currentColor}
    input[type=number] {text-align:end;font-variant-numeric:tabular-nums}
    .guard {margin:0 0 8px;color:var(--muted);font-size:14px}
    .notice {background:var(--tint)}
    .warn {background:#fff0d3;color:#704908}
    section,details {border-top:1px solid var(--line)}
    .row {display:flex;align-items:center;justify-content:space-between;gap:12px;padding:5px 0}
    .row select,.row input {max-width:55%}
    .row input {width:110px}
    .row button[role=switch] {padding:3px;width:48px;min-height:28px;flex:none;border-radius:20px;
      background:var(--muted);border:0}
    button[role=switch]::after {content:"";display:block;width:22px;height:22px;border-radius:50%;background:white}
    .row button[aria-checked=true] {background:#00867a}
    button[aria-checked=true]::after {margin-left:auto}
    summary {color:var(--muted);font-size:14px}
    .grid {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr));gap:7px;padding-top:0}
    .grid button {display:block;text-align:left;background:var(--tint);border:none}
    .grid small {font-weight:400;margin:0 0 4px}
    .fields {padding:0 20px 10px}
    .fields p {margin:0 0 12px;color:var(--muted);font-size:13px}
    .fields button {width:100%;display:flex;align-items:center;justify-content:space-between;
      gap:12px;padding:8px 0;text-align:start;border:0;border-top:1px solid var(--line);border-radius:0}
    .fields span {font-weight:400}
    .fields code {display:block;color:var(--muted);font-size:12px;margin-top:2px}
    .fields b {text-align:end;font-variant-numeric:tabular-nums}
    .indicator {display:inline-block;vertical-align:1px;width:9px;height:9px;
      border-radius:50%;border:1px solid var(--muted);margin-inline-end:6px}
    .indicator.on {background:var(--accent);border-color:var(--accent)}
    @container(min-width:560px) {
      .fields .group {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:24px}
      .fields h3,.fields button:only-of-type {grid-column:1/-1}
    }
    @container(max-width:390px) {
      header,.hero,nav,.notice,section,summary,.grid,.fields,.metrics {padding-inline:14px}
      .hero {gap:10px;flex-wrap:wrap}
      .hero svg {width:50px}
      .hero strong,.time b {font-size:18px}
      .hero div:first-of-type {flex-basis:110px}
      .row {flex-wrap:wrap}
      .row select {max-width:100%;flex:1 0 120px}
      .grid {grid-template-columns:1fr 1fr}
    }
  `;

  get labels() { return this.hass?.language?.startsWith("ru") ? TEXT.ru : TEXT.en; }
  plan() { return bindProfile(this.profile,this.devices || [],this.hass?.states || {},this.selected); }

  _label(row, plan) {
    const name = row.attrs.friendly_name || row.field || row.role || row.domain;
    const title = name.startsWith(plan.device.name + " ") ? name.slice(plan.device.name.length+1) : name;
    // Keep explicitly named sensors and translated plugin labels intact.
    const normalize = value => value.replace(/[ _]/g,"").toLowerCase();
    if (row.field && normalize(title) === normalize(row.field)) {
      if (row.caption) return row.caption;
      if (!["sensor","binary_sensor"].includes(row.domain)) return title;
      const locale = this.hass.language?.split("-")[0];
      const labels = PROFILE_LABELS[locale]?.[this.profile.device.type];
      if (labels && Object.hasOwn(labels,row.field)) return labels[row.field];
    }
    return title;
  }

  _value(row, value = row?.value) {
    if (!row || value == null || ["unknown","unavailable"].includes(value)) return "—";
    const state = this.hass.states[row.id];
    if (this.hass.formatEntityState) return this.hass.formatEntityState(state, value);
    return value + (row.attrs.unit_of_measurement ? " " + row.attrs.unit_of_measurement : "");
  }

  _reading(row) {
    const value = this._value(row);
    if (row.domain !== "binary_sensor" || !["on","off"].includes(row.value)) return value;
    return html`<i class="indicator ${row.value}" aria-hidden="true"></i>${value}`;
  }

  _metrics(native) {
    if (!native || ["unknown","unavailable"].includes(native.value)) return nothing;
    const t = this.labels, attrs = native.attrs;
    const metrics = [];
    if (native.domain === "light") {
      if (native.value==="on" && Number.isFinite(attrs.brightness) &&
          attrs.brightness >= 0 && attrs.brightness <= 255) {
        metrics.push([t.brightness, Math.round(attrs.brightness*100/255)+" %"]);
      }
    } else {
      const unit = this.hass.config?.unit_system?.temperature || "";
      if (Number.isFinite(attrs.current_temperature)) metrics.push([t.temperature,attrs.current_temperature+" "+unit]);
      if (Number.isFinite(attrs.temperature)) metrics.push([t.target,attrs.temperature+" "+unit]);
      if (Number.isFinite(attrs.current_humidity)) metrics.push([t.humidity,attrs.current_humidity+" %"]);
    }
    return metrics.length ? html`<dl class="metrics">${metrics.map(([label,value])=>
      html`<div><dt>${label}</dt><dd>${value}</dd></div>`)}
    </dl>` : nothing;
  }

  _settings(plan, rows) {
    const t = this.labels;
    const builtin = rows.filter(r=>!r.field);
    const custom = profileSections(rows.filter(r=>r.field),this.profile.layout,this.hass.language);
    if (!builtin.length) return custom;
    const title = plan.program
      ? plan.program.role==="cook_mode" ? t.cookingSettings : t.cycle
      : t.settings;
    return [{title,rows:builtin},...custom];
  }

  async _send(plan, row, value) {
    if (this.busy) return;
    const current = this.plan();
    if (current.device?.id !== plan.device.id) return;
    const request = requestFor(current,row.id,value);
    if (!request || JSON.stringify(request) !== JSON.stringify(requestFor(plan,row.id,value))) return;
    this.busy = true;
    this.error = "";
    try {
      await this.hass.callService(...request);
    } catch (error) {
      this.error = error?.message || this.labels.failed;
    } finally {
      this.busy = false;
    }
  }

  _info(row) {
    this.dispatchEvent(new CustomEvent("hass-more-info",{
      bubbles:true, composed:true, detail:{entityId:row.id},
    }));
  }

  _control(plan, row, sharedReason) {
    const title = this._label(row,plan);
    const locked = this.busy || row.disabled || ["sending","accepted"].includes(plan.feedback?.state);
    const reason = !sharedReason && row.attrs.holabrain_blocked;
    const label = html`<span>${title}${reason ? html`<small>${this.labels[reason] || this.labels.blocked}</small>`:nothing}</span>`;
    if (row.domain === "select") return html`<label class="row">${label}
      <select ?disabled=${locked} aria-label=${title} @change=${e=>{
        const option=e.target.value;
        e.target.value=row.value;
        this._send(plan,row,option);
      }}>
        ${!row.options.includes(row.value) ? html`<option selected disabled>${this.labels.choose}</option>` : nothing}
        ${row.options.map(v=>html`<option value=${v} .selected=${row.value===v}>${this._value(row,v)}</option>`)}
      </select></label>`;
    if (row.domain === "number") return html`<label class="row">${label}
      <input type="number" aria-label=${title} placeholder="—"
        .value=${Number.isFinite(Number(row.value)) ? row.value : ""} min=${row.attrs.min}
        max=${row.attrs.max} step=${row.attrs.step} ?disabled=${locked} @change=${e=>{
          const v=e.target.valueAsNumber;
          e.target.value=row.value;
          this._send(plan,row,v);
        }}>${row.attrs.unit_of_measurement || ""}</label>`;
    if (row.domain === "switch") return html`<div class="row">${label}
      <button role="switch" aria-label=${title} aria-checked=${row.value==="on"?"true":"false"}
        ?disabled=${locked} @click=${()=>this._send(plan,row)}></button></div>`;
    return html`<div class="row"><button ?disabled=${locked} @click=${()=>this._send(plan,row)}>${title}</button></div>`;
  }

  render() {
    const p = this.plan(), t = this.labels;
    if (p.error) return html`<article><div role="status" class="notice">${t[p.error]}</div></article>`;
    if (p.status === "offline") return html`<article>
      <header><div><h2>${p.device.name}</h2><small>${p.device.model}</small></div></header>
      <div class="hero" role="status">${illustration(this.profile.device.type)}<strong>${t.offline}</strong></div>
    </article>`;
    const active = p.active && p.status !== "pause";
    const program = p.active ? p.current || p.program : null;
    const caption = {power_off:"off",pause:"paused"}[p.status] || p.status;
    const busy = this.busy || ["sending","accepted"].includes(p.feedback?.state);
    const stages = confirmedStages(p.stage?.value, p.program?.attrs.reported_cycle_stages, p.stage?.options);
    const step = stages.indexOf(p.stage?.value);
    const notices = new Set(p.alerts.map(row => row.role==="door" ? t.door_open :
      this._label(row,p)+" · "+this._value(row)));
    const block = p.action?.attrs.holabrain_blocked;
    if (block) notices.add(t[block] || t.blocked);
    const settings = p.program ? [p.program,...p.controls] : p.controls;
    const reason = settings[0]?.attrs.holabrain_blocked;
    const sharedReason = reason && settings.every(row=>row.attrs.holabrain_blocked===reason)
      ? t[reason] || t.blocked : null;
    const readings = p.readings.filter(row=>!row.field);
    const fields = p.readings.filter(row=>row.field);
    const groups = profileSections(fields,this.profile.layout,this.hass.language);
    const feedback = p.feedback?.state;
    const show = row => row && this._value(row)!=="—";
    return html`<article aria-busy=${busy?"true":"false"}>
      <header><div><h2>${p.device.name}</h2><small>${p.device.model}</small></div>
        ${p.native ? html`<button @click=${()=>this._info(p.native)}>${t.open}</button>` : nothing}
      </header>
      <div class="hero ${active?"active":""}" role="status">
        ${illustration(this.profile.device.type)}
        <div><strong>${t[caption] || caption}</strong>
          <small>${[p.native,program,p.stage].filter(show).map(r=>this._value(r)).join(" · ")}</small>
          ${stages.length ? html`<small>${t.stage} ${step+1} ${t.of} ${stages.length}</small>` : nothing}
        </div>
        ${show(p.time)?html`<div class="time"><small>${t.left}</small><b>${this._value(p.time)}</b></div>`:nothing}
      </div>
      ${stages.length ? html`<div class="rail" role="list">
        ${stages.map((v,i)=>html`<span role="listitem" class=${i<step?"done":""}
          aria-current=${i===step?"step":"false"} aria-label=${this._value(p.stage,v)}
          title=${this._value(p.stage,v)}></span>`)}
      </div>` : nothing}
      ${this._metrics(p.native)}
      ${notices.size?html`<div class="notice warn">${[...notices].join(" · ")}</div>`:nothing}
      ${p.power||p.action ? html`<nav>
        ${p.power ? html`<button data-action="power" ?disabled=${busy||p.power.disabled}
          @click=${()=>this._send(p,p.power)}>${p.power.value==="on"?t.power_off:t.power_on}</button>` : nothing}
        ${p.action ? html`<button data-action=${p.action.caption} class="primary" ?disabled=${busy||p.action.disabled}
          @click=${()=>this._send(p,p.action)}>${t[p.action.caption]}</button>`:nothing}
      </nav>`:nothing}
      ${this.error||busy||t[feedback] ? html`<div class="notice" role="status">${this.error||t[feedback]||t.send}</div>`:nothing}
      ${settings.length ? html`<section aria-label=${t.settings}>
        ${sharedReason && !notices.has(sharedReason) ? html`<p class="guard">${sharedReason}</p>` : nothing}
        ${this._settings(p,settings).map(group=>html`<div class="group">
          ${group.title ? html`<h3>${group.title}</h3>` : nothing}
          ${group.rows.map(row=>this._control(p,row,sharedReason))}
        </div>`)}
      </section>`:nothing}
      ${readings.length ? html`<details ?open=${readings.length<=6 || (!settings.length && !p.power)}>
        <summary>${t.readings} · ${readings.length}</summary>
        <div class="grid">${readings.map(row=>html`<button @click=${()=>this._info(row)}>
          <small>${this._label(row,p)}</small>${this._reading(row)}</button>`)}</div>
      </details>`:nothing}
      ${fields.length ? html`<details ?open=${!readings.length && !settings.length && !p.power}>
        <summary>${t.fields} · ${fields.length}</summary>
        <div class="fields">
          <p>${t.fieldHint}</p>
          ${groups.map(group=>html`<div class="group">
            ${group.title || groups.length>1 ? html`<h3>${group.title || t.other}</h3>` : nothing}
            ${group.rows.map(row=>html`<button @click=${()=>this._info(row)}>
              <span>${this._label(row,p)}<code>${row.field}</code></span><b>${this._reading(row)}</b>
            </button>`)}
          </div>`)}
        </div>
      </details>`:nothing}
    </article>`;
  }
}

if (!customElements.get("holabrain-profile-view")) customElements.define("holabrain-profile-view",ProfileView);
