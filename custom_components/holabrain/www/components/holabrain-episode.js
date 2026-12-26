// Read-only player for a single anonymised episode. All time values are relative seconds.
import { LitElement, css, html, nothing } from "../vendor/lit.js";

const labels = {
  wash:["Мойка","Wash"], main_wash:["Основная мойка","Main wash"],
  pre_wash:["Предварительная мойка","Pre-wash"], rinse:["Ополаскивание","Rinse"],
  drying:["Сушка","Drying"], spin:["Отжим","Spin"], idle:["Ожидание","Idle"],
  standby:["Ожидание","Standby"], finished:["Завершено","Finished"],
  preheating:["Разогрев","Preheating"], cooking:["Приготовление","Cooking"],
  cook_complete:["Готово","Done"], running:["В работе","Running"], pause:["Пауза","Paused"],
  power:["Питание","Power"], off:["Выкл.","Off"], on:["Вкл.","On"],
  open:["Открыта","Open"], closed:["Закрыта","Closed"], door:["Дверь","Door"],
  remaining_time:["Осталось","Remaining"], machine_status:["Состояние","Status"],
  fault:["Ошибка","Fault"], none:["Нет","None"], program:["Программа","Program"],
  temperature:["Температура","Temperature"], eco:["Эко","Eco"], intensive:["Интенсивная","Intensive"],
  quick:["Быстрая","Quick"], unknown:["Без программы","No program"],
  phase:["Фаза","Phase"], wash_stage:["Этап мойки","Wash stage"],
  washing_phase:["Этап стирки","Laundry phase"], cycle_phase:["Фаза цикла","Cycle phase"],
  stage:["Этап","Stage"], state:["Состояние","State"], door_open:["Дверь открыта","Door open"],
  operating_state:["Рабочее состояние","Operating state"], cycle_state:["Цикл","Cycle"],
  paused:["Пауза","Paused"], error:["Ошибка","Error"], heating:["Нагрев","Heating"],
  cooling:["Охлаждение","Cooling"], delay:["Отсрочка","Delay"],
  timer:["Таймер","Timer"], elapsed_time:["Прошло","Elapsed"],
  power_off:["Выкл.","Off"], complete:["Завершено","Complete"],
  error_code:["Код ошибки","Error code"], fault_code:["Код сбоя","Fault code"],
  oven_fault:["Ошибка духовки","Oven fault"], child_lock:["Защита от детей","Child lock"],
  locked:["Заблокировано","Locked"], unlocked:["Разблокировано","Unlocked"],
  preheat_finish:["Разогрев завершён","Preheated"], cotton:["Хлопок","Cotton"],
  synthetic:["Синтетика","Synthetic"], wool:["Шерсть","Wool"], auto:["Авто","Auto"],
};
const temperatures = ["temperature","working_temperature","current_temperature","water_temperature"];
const palette = ["#08766e","#3167aa","#824e9b","#9a6217","#2c748e"];

function duration(seconds) {
  const t = Math.max(0, Math.floor(seconds || 0));
  const pad = n => String(n).padStart(2, "0");
  return [Math.floor(t / 3600), pad(Math.floor(t / 60) % 60), pad(t % 60)].join(":");
}

class HolabrainEpisode extends LitElement {
  static properties = {
    history:{ attribute:false }, language:{ type:String }, _at:{ state:true },
    _playing:{ state:true },
  };

  static styles = css`
    :host {
      display:block; min-width:0; container-type:inline-size;
      --ink:var(--primary-text-color,#173b44);
      --muted:var(--secondary-text-color,#50666e);
      --rule:var(--divider-color,#d7e3e5);
      --sea:#08766e;
      color:var(--ink); font-size:15px; line-height:1.45; font-variant-numeric:tabular-nums;
    }
    * { box-sizing:border-box; min-width:0; overflow-wrap:anywhere; }
    button,select,input,summary { font:inherit; cursor:pointer; color:inherit; }
    button,select {
      min-height:44px; padding:7px 13px; border:1px solid var(--rule);
      border-radius:9px; background:var(--card-background-color,#fff);
    }
    button:hover, select:hover { border-color:currentColor; }
    :focus-visible { outline:3px solid var(--primary-color,#3072cb); outline-offset:3px; }
    h3,h4,p,figure,dl,dd { margin:0; }
    h3 { font-size:clamp(22px,4cqi,32px); line-height:1.2; }
    small,dt,.muted { color:var(--muted); font-size:13px; }
    .row { display:flex; flex-wrap:wrap; align-items:center; gap:8px 14px; }
    .head { justify-content:space-between; }
    .readout { font-size:24px; font-weight:650; }
    section { padding:16px 0; }
    .timeline { margin:16px 0 10px; }
    svg { display:block; width:100%; height:104px; }
    figcaption { display:flex; justify-content:space-between; gap:8px; }
    .bands { display:flex; gap:2px; height:12px; }
    .bands span:first-child { border-radius:5px 0 0 5px; }
    .bands span:last-child { border-radius:0 5px 5px 0; }
    input { width:100%; height:30px; margin:0; accent-color:var(--sea); display:block; }
    .phase { display:inline-flex; gap:7px; align-items:center; border-color:transparent;
      padding:5px 8px; background:none; text-align:left; font-size:14px; }
    .phase[aria-current=true] { border-color:currentColor; }
    .dot { width:11px; height:11px; border-radius:50%; flex:none; }
    .transport { margin:14px 0; }
    [data-play] { background:var(--sea); color:white; border:0; font-weight:600; }
    output { margin-left:auto; }
    dl { display:flex; flex-wrap:wrap; gap:10px 24px; }
    dd { font-weight:600; }
    details { border-top:1px solid var(--rule); padding:4px 0; }
    summary { font-weight:600; padding:11px 0; }
    .scroll { overflow:auto; margin:4px 0 16px; }
    table { border-spacing:3px; width:100%; font-size:14px; }
    caption { font-weight:600; text-align:left; margin-bottom:6px; }
    th,td { min-width:65px; padding:5px 7px; text-align:center; }
    th { font-weight:500; overflow-wrap:normal; }
    thead th { vertical-align:bottom; }
    tbody th { text-align:left; position:sticky; left:0; background:var(--card-background-color,#fff); }
    td { background:color-mix(in srgb,var(--ink) 5%,transparent); border-radius:4px; }
    [data-count]:not([data-count="0"]) { background:var(--sea); color:white; }
    article { padding:8px 0 14px; }
    article + article { border-top:1px solid var(--rule); }
    ul { list-style:none; margin:6px 0; padding:0; }
    li { display:flex; flex-wrap:wrap; gap:0 12px; padding:4px 0; }
    li span:first-child { flex:1 1 36%; }
    @container(max-width:440px) {
      .row { gap:6px; }
      output { order:-1; flex-basis:100%; }
      .phase { padding:4px; }
    }
  `;

  constructor() {
    super();
    this.language = "en";
    this._at = 0;
    this._speed = 60;
  }

  _t(ru,en) { return this.language?.startsWith("ru") ? ru : en; }

  _name(key) {
    if (typeof key === "boolean") key = key ? "on" : "off";
    return Object.hasOwn(labels,key) ? this._t(...labels[key]) : String(key).replaceAll("_"," ");
  }

  willUpdate(changed) {
    if (changed.has("history") || changed.has("language")) {
      this._evidence = this._details();
    }
    if (!changed.has("history")) return;
    this._pause();
    this._at = 0;
    this._frames = this.history?.episode || [];
    this._end = this._frames.at(-1)?.at_s || 0;
    this._cycle = this.history?.cycles?.[this.history.episode_cycle ?? 0];
    let start = 0;
    this._phases = (this._cycle?.phases || []).map((p,i) => {
      const segment = {...p, start, color:palette[i % palette.length]};
      start += p.duration_s;
      return segment;
    });
    this._temp = temperatures.find(key => this._frames.some(f => Number.isFinite(f.state[key])));
    this._chart = this._temperatureChart();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._pause();
  }

  _pause() {
    clearInterval(this._timer);
    this._playing = false;
  }

  _seek(t) {
    this._pause();
    this._at = Math.max(0, Math.min(this._end,t));
  }

  _toggle() {
    if (this._playing) return this._pause();
    if (this._at >= this._end) this._at = 0;
    this._playing = true;
    let last = performance.now();
    this._timer = setInterval(() => {
      const now = performance.now();
      this._at = Math.min(this._end, this._at + (now - last) * this._speed / 1000);
      last = now;
      if (this._at >= this._end) this._pause();
    }, 100);
  }

  _temperatureChart() {
    if (!this._temp) return null;
    const values = this._frames.map(f => f.state[this._temp]).filter(Number.isFinite);
    const low = Math.min(...values), high = Math.max(...values);
    const line = [];
    let newSegment = true;
    for (const {state, at_s} of this._frames) {
      const n = state[this._temp];
      if (!Number.isFinite(n)) { newSegment = true; continue; }
      const y = high === low ? 50 : 93 - 86 * (n - low) / (high - low);
      line.push(`${newSegment ? "M" : "L"}${at_s * 1000 / (this._end || 1)} ${y}`);
      newSegment = false;
    }
    return {low, high, path:line.join(" ")};
  }

  _timeline() {
    const chart = this._chart;
    const x = this._at * 1000 / (this._end || 1);
    const description = chart && `${this._name("temperature")} ${chart.low}–${chart.high} °C`;
    return html`<figure class="timeline">
      ${chart ? html`
        <figcaption class="muted">${description}</figcaption>
        <svg role="img" aria-label=${description} viewBox="0 0 1000 100"
             preserveAspectRatio="none">
          <path d="M0 7H1000M0 50H1000M0 93H1000" stroke="var(--rule)" fill="none" />
          <path d=${chart.path} fill="none" stroke="#cf631d" stroke-width="3"
                stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke" />
          <line x1=${x} x2=${x} y1="0" y2="100" stroke="currentColor"
                stroke-width="2" vector-effect="non-scaling-stroke" />
        </svg>` : nothing}
      <div class="bands" aria-hidden="true">${this._phases.map(p => html`
        <span style=${`background:${p.color};flex:${Number(p.duration_s)}`}></span>`)}</div>
      <input type="range" min="0" max=${this._end} step="any" .value=${String(this._at)}
        @input=${e => this._seek(e.target.valueAsNumber)}
        aria-label=${this._t("Время цикла","Cycle position")} aria-valuetext=${duration(this._at)}>
    </figure>
    <div class="row">${this._phases.map(p => html`
      <button class="phase" data-phase=${p.phase}
          @click=${() => this._seek(p.start)}
          aria-current=${this._at >= p.start && this._at < p.start + p.duration_s}>
        <span class="dot" style=${`background:${p.color}`}></span>
        ${this._name(p.phase)} <small>${duration(p.duration_s)}</small>
      </button>`)}</div>`;
  }

  _matrix(name,graph) {
    const nodes = graph.nodes || [], edges = graph.edges || [];
    if (!nodes.length) return nothing;
    const counts = new Map(edges.map(e => [JSON.stringify([e.from,e.to]),e.count]));
    const from = this._t("Из","From"), to = this._t("В","To");
    const count = this._t("Переходы","Transitions");
    return html`<div class="scroll" tabindex="0" role="region" aria-label=${this._name(name)}>
      <table data-track=${name}>
        <caption>${this._name(name)}</caption>
        ${nodes.length > 12 ? html`
          <thead><tr><th>${from}</th><th>${to}</th><th>${count}</th></tr></thead>
          <tbody>${edges.map(e => html`<tr><th scope="row">${this._name(e.from)}</th>
              <td>${this._name(e.to)}</td><td>${e.count}</td></tr>`)}</tbody>`
        : html`
          <thead><tr><th>${from} / ${to}</th>
            ${nodes.map(n => html`<th scope="col">${this._name(n)}</th>`)}
          </tr></thead>
          <tbody>${nodes.map(a => html`<tr><th scope="row">${this._name(a)}</th>
            ${nodes.map(b => {
              const n = counts.get(JSON.stringify([a,b])) ?? 0;
              return html`<td data-count=${n}>${n || "·"}</td>`;
            })}</tr>`)}</tbody>`}
      </table>
    </div>`;
  }

  _details() {
    const {cycles=[],graph={},programs=[],phase_field} = this.history || {};
    return html`
      ${cycles.length ? html`<details data-cycles>
        <summary>${this._t("Циклы","Cycles")} (${cycles.length})</summary>
        ${cycles.map((c,i) => html`<article>
          <div class="row head">
            <h4>${i+1}. ${this._name(c.program ?? "unknown")}</h4>
            <span>${duration(c.duration_s)}</span>
          </div>
          ${c.complete ? nothing : html`<small>${this._t("Неполная запись","Partial")}</small>`}
          <ul>${c.phases.map(p => html`<li>
            <span>${this._name(p.phase)}</span>
            ${p.temperature
              ? html`<span>${p.temperature.min}–${p.temperature.max} °C</span>` : nothing}
            <span>${duration(p.duration_s)}</span>
          </li>`)}</ul>
        </article>`)}
        ${programs.length ? html`<h4>${this._t("Средняя длительность","Mean duration")}</h4>
          <ul>${programs.map(p => html`<li>
            <span>${this._name(p.program ?? "unknown")} (${p.count})</span>
            <span>${duration(p.duration_s.mean)}</span>
          </li>`)}</ul>` : nothing}
      </details>` : nothing}
      ${graph.nodes?.length || Object.keys(graph.tracks || {}).length
        ? html`<details data-transitions>
            <summary>${this._t("Наблюдаемые переходы","Observed transitions")}</summary>
            <p class="muted">${this._t(
              "Строка задаёт исходное состояние, столбец — следующее. Число показывает частоту перехода.",
              "Rows show starting states. Columns show next states. Cells count transitions."
            )}</p>
            ${this._matrix(phase_field || "phase",graph)}
            ${Object.entries(graph.tracks || {}).map(([key,g]) => this._matrix(key,g))}
          </details>` : nothing}
    `;
  }

  render() {
    return html`${this._player()}${this._evidence}`;
  }

  _player() {
    if (!this._frames.length) return html`<p>${this._t("Нет записи цикла","No cycle recorded")}</p>`;
    const state = this._frames.findLast(f => f.at_s <= this._at)?.state || {};
    const field = this.history.phase_field;
    return html`<section>
      <div class="row head">
        <div>
          <small>${this._t("Запись цикла","Recorded cycle")} ·
            ${this._name(this._cycle?.program ?? "unknown")}
            ${this._cycle?.complete === false ? this._t(" (часть)"," (partial)") : nothing}</small>
          <h3>${this._name(state[field] ?? "idle")}</h3>
        </div>
        ${Number.isFinite(state[this._temp]) ?
          html`<strong class="readout">${state[this._temp]} °C</strong>` : nothing}
      </div>
      ${this._timeline()}
      <div class="row transport">
        <button data-play ?disabled=${!this._end} @click=${this._toggle}>${this._playing
          ? this._t("Пауза","Pause") : this._t("Воспроизвести","Play")}</button>
        <select aria-label=${this._t("Скорость","Speed")}
            @change=${e => { this._speed = Number(e.target.value); }}>
          ${[1,10,60,180].map(n => html`<option value=${n} ?selected=${n === this._speed}>
            ${n}×</option>`)}
        </select>
        <output>${duration(this._at)} / ${duration(this._end)}</output>
      </div>
      <dl>${Object.entries(state)
        .filter(([key]) => key !== this._temp && key !== field && key !== "program")
        .map(([key,v]) => html`<div><dt>${this._name(key)}</dt>
          <dd>${this._name(v)}</dd></div>`)}</dl>
      ${this.history.warnings?.includes("episode_sampled")
        ? html`<small>${this._t("На шкале показана часть измерений.",
          "The timeline shows a sample of readings.")}</small>` : nothing}
    </section>`;
  }
}

if (!customElements.get("holabrain-episode")) {
  customElements.define("holabrain-episode", HolabrainEpisode);
}
