/** Copy a displayed cloud value without requiring a secure LAN origin. */
import { LitElement, css, html, define } from "../lit-base.js";
import { translator } from "../i18n.js";

class HolabrainCopyButton extends LitElement {
  static get properties() {
    return {
      value: { attribute: false },
      hass: { type: Object },
      label: { type: String },
      _status: { state: true },
      _busy: { state: true },
    };
  }

  constructor() {
    super();
    this.value = undefined;
    this.hass = null;
    this.label = "";
    this._status = "";
    this._busy = false;
    this._resetTimer = null;
  }

  static get styles() {
    return css`
      :host { display: inline-flex; flex: 0 0 auto; vertical-align: middle; }
      button { display: inline-grid; place-items: center; width: 32px; height: 32px;
        border: 0; border-radius: 6px; padding: 6px; cursor: pointer;
        color: var(--secondary-text-color, #636b75); background: transparent;
        transition: background-color 140ms, color 140ms; }
      button:hover:not(:disabled) { color: var(--primary-color, #0288d1);
        background: var(--secondary-background-color, #f3f5f7); }
      button:focus-visible { outline: 2px solid var(--primary-color, #0288d1); outline-offset: 2px; }
      button:disabled { opacity: 0.4; cursor: default; }
      button.copied { color: var(--success-color, #21865b); }
      button.failed { color: var(--error-color, #c62828); }
      svg { width: 18px; height: 18px; fill: currentColor; }
      .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
      @media (pointer: coarse) { button { width: 40px; height: 44px; } }
      @media (prefers-reduced-motion: reduce) { button { transition: none; } }
    `;
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearTimeout(this._resetTimer);
    this._resetTimer = null;
  }

  _fallbackCopy(text) {
    let active = document.activeElement;
    while (active?.shadowRoot?.activeElement) active = active.shadowRoot.activeElement;
    const selection = active && typeof active.selectionStart === "number"
      ? [active.selectionStart, active.selectionEnd, active.selectionDirection] : null;
    const field = document.createElement("textarea");
    field.value = text;
    field.readOnly = true;
    field.tabIndex = -1;
    field.setAttribute("aria-hidden", "true");
    Object.assign(field.style, { position: "fixed", left: "0", top: "0", opacity: "0",
      width: "1px", height: "1px", padding: "0", border: "0", pointerEvents: "none" });
    document.body.append(field);
    try {
      field.focus({ preventScroll: true });
      field.select();
      if (!document.execCommand?.("copy")) throw new Error("copy unavailable");
    } finally {
      field.remove();
      active?.focus?.({ preventScroll: true });
      if (selection && typeof active.setSelectionRange === "function") {
        active.setSelectionRange(...selection);
      }
    }
  }

  async _copy() {
    if (this.value === undefined || this._busy) return;
    this._busy = true;
    this._status = "";
    clearTimeout(this._resetTimer);
    try {
      const text = typeof this.value === "string" ? this.value : JSON.stringify(this.value, null, 2);
      if (typeof text !== "string") throw new Error("unsupported value");
      try {
        if (!navigator.clipboard?.writeText) throw new Error("secure clipboard unavailable");
        await navigator.clipboard.writeText(text);
      } catch {
        this._fallbackCopy(text);
      }
      this._status = "copied";
    } catch {
      this._status = "failed";
    } finally {
      this._busy = false;
      if (this.isConnected) this._resetTimer = setTimeout(() => { this._status = ""; }, 2000);
    }
  }

  render() {
    const t = translator(this.hass);
    const label = this.label || t("copy");
    const message = this._status === "copied" ? t("copy_success")
      : this._status === "failed" ? t("copy_failed") : "";
    return html`<button type="button" class=${this._status} title=${message || label}
      aria-label=${label} aria-busy=${this._busy ? "true" : "false"}
      aria-disabled=${this.value === undefined || this._busy ? "true" : "false"}
      ?disabled=${this.value === undefined} @click=${this._copy}>
      ${this._status === "copied" ? html`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 16.2-4.2-4.2-1.4 1.4L9 19l12-12-1.4-1.4z"></path></svg>`
        : html`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16 1H4a2 2 0 0 0-2 2v14h2V3h12V1zm3 4H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2zm0 16H8V7h11v14z"></path></svg>`}
    </button><span class="sr-only" role="status" aria-live="polite">${message}</span>`;
  }
}

define("holabrain-copy-button", HolabrainCopyButton);
