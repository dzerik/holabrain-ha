import assert from "node:assert/strict";
import test from "node:test";
import { estimateSummary } from "../../custom_components/holabrain/www/components/estimates.js";

const row = {
  source: "manual", source_url: "https://example.com/manual.pdf#page=32",
  water_l: [9.8, 13.1], energy_kwh: [0.79, 1.51], total_cost: [5.625, 10.47], currency: "RUB",
};

test("the selected variant displays localized ranges, units, currency and source", () => {
  const summary = estimateSummary({auto: {none: row}}, "auto", "none", "ru-RU");
  assert.equal(summary.water, "9,8–13,1 л");
  assert.equal(summary.energy, "0,79–1,51 кВт·ч");
  assert.match(summary.total, /5,63.*10,47.*₽/);
  assert.equal(summary.url, row.source_url);
  assert.equal(summary.source, "Руководство");
});

test("unknown variants, unavailable or malformed rows never show a baseline", () => {
  const table = {eco: {none: row}};
  assert.equal(estimateSummary(table, "eco", "turbo_speed"), null);
  assert.equal(estimateSummary(table, "eco", "unknown"), null);
  assert.equal(estimateSummary(undefined, "eco", "none"), null);
  const broken = {eco: {none: {source: "manual", water_l: [13, 9.5], energy_kwh: "invalid"}}};
  assert.equal(estimateSummary(broken, "eco", "none"), null);
});

test("only the known resource carries its price, including an explicit free tariff", () => {
  const soak = {source: "profile", water_l: 3.6, currency: "USD", water_cost: 0};
  const summary = estimateSummary({soak: {none: soak}}, "soak", "none");
  assert.equal(summary.water, "3.6 L ($0.00)");
  assert.equal(summary.energy, null);
  assert.equal(summary.total, null);
  assert.equal(summary.source, "Appliance profile");
  assert.equal(summary.url, null);
});

test("estimates are useful without prices and links are HTTPS only", () => {
  const base = {source: "manual", water_l: 8, source_url: "javascript:alert(1)"};
  const summary = estimateSummary({eco: {none: base}}, "eco", "none", "kk");
  assert.equal(summary.water, "8 л");
  assert.equal(summary.url, null);
  assert.equal(summary.total, null);
});
