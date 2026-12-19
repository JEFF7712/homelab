import assert from "node:assert/strict";
import { test } from "node:test";
import { graphics } from "./graphics.js";

test("High by default, manual Low persists and High restores the full budget", () => {
  const saved = new Map();
  const browser = {
    localStorage: {
      getItem: (key) => saved.get(key),
      setItem: (key, value) => saved.set(key, value),
    },
  };
  const select = new EventTarget();
  const settings = graphics(select, browser);
  assert.equal(select.value, "high");
  assert.equal(settings.high, true);
  assert.equal(settings.pixelRatio(800, 600, 1), 1);
  const ratio = () => settings.pixelRatio(2000, 1200, 2);
  assert.equal(ratio(), Math.sqrt(2300000 / 2400000));
  select.value = "low";
  select.dispatchEvent(new Event("change"));
  assert.equal(settings.high, false);
  assert.equal(ratio(), Math.sqrt(960000 / 2400000));
  assert.equal(graphics(new EventTarget(), browser).high, false);
  select.value = "high";
  select.dispatchEvent(new Event("change"));
  assert.equal(graphics(new EventTarget(), browser).high, true);
});

test("blocked storage never prevents manual graphics changes", () => {
  const browser = {
    get localStorage() {
      throw new Error("disabled");
    },
  };
  const select = new EventTarget();
  const settings = graphics(select, browser);
  assert.equal(settings.high, true);
  select.value = "low";
  select.dispatchEvent(new Event("change"));
  assert.equal(settings.high, false);
});
