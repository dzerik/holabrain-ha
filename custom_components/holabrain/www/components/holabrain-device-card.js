/**
 * <holabrain-device-card> — picks the right layout for a device.
 *
 * The one element hosts embed: it resolves the device's category and delegates
 * to the dedicated card when there is one, or to the generic card otherwise.
 * Adding a category later means adding one branch here plus the new card
 * module — no host has to change.
 *
 * Property: `deviceId` — device registry id; empty renders the first device.
 */

import { css, html, nothing, define } from "../lit-base.js";
import { HolabrainDeviceBase } from "./holabrain-device-base.js";
import { CATEGORY } from "../ha-registry.js";
import "./holabrain-dishwasher-card.js";
import "./holabrain-generic-card.js";

class HolabrainDeviceCard extends HolabrainDeviceBase {
  static styles = css`
    :host {display:block;min-width:0}
    .feedback {display:flex;align-items:center;gap:8px;font-size:13px;
      padding:6px 12px 10px;color:var(--secondary-text-color);flex-wrap:wrap}
    .feedback::before {content:"";width:8px;height:8px;border-radius:50%;
      background:var(--primary-color)}
    .confirmed::before {background:var(--success-color,green)}
    .failed::before,.unconfirmed::before {background:var(--warning-color,orange)}
    time {margin-inline-start:auto;font-variant-numeric:tabular-nums}
  `;

  render() {
    const device = this.device;
    if (!this.hass || !device) return nothing;
    return html`${this._feedback()}${this._appliance(device)}`;
  }

  _feedback() {
    const state = this.stateOf("command_status");
    if (!state || state === "idle") return nothing;
    const source = this.attrOf("command_status", "source");
    const sent = new Date(this.attrOf("command_status", "sent_at"));
    const time = Number.isFinite(sent.getTime()) ? sent.toLocaleTimeString(
      this.hass.language, {timeZone:this.hass.config?.time_zone}
    ) : "";
    return html`<div class="feedback ${state}" role="status" aria-live="polite">
      ${this.displayOf("command_status")}
      ${source ? html`<small>· ${source.toUpperCase()}</small>` : nothing}
      ${time ? html`<time datetime=${sent.toISOString()}>${time}</time>` : nothing}
    </div>`;
  }

  _appliance(device) {
    switch (device.category) {
      case CATEGORY.DISHWASHER:
        return html`<holabrain-dishwasher-card
          .hass=${this.hass}
          .deviceId=${device.id}
        ></holabrain-dishwasher-card>`;
      default:
        return html`<holabrain-generic-card
          .hass=${this.hass}
          .deviceId=${device.id}
        ></holabrain-generic-card>`;
    }
  }
}

define("holabrain-device-card", HolabrainDeviceCard);
