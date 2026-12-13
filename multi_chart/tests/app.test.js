import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const root = new URL("../", import.meta.url);
const html = readFileSync(new URL("static/index.html", root), "utf8");
const app = readFileSync(new URL("static/app.js", root), "utf8");
const css = readFileSync(new URL("static/style.css", root), "utf8");

test("dashboard markup contains every element its client script controls", () => {
  const ids = [...app.matchAll(/byId\("([a-z0-9-]+)"\)/g)].map(match => match[1]);
  const missing = [...new Set(ids)].filter(id => !new RegExp(`\\bid=["']${id}["']`).test(html));
  assert.deepEqual(missing, []);
});

test("detail view provides zoom, drawings, manual trade levels and live preview", () => {
  for (const id of ["detail-canvas", "detail-preview", "drawing-help", "drawing-clear", "manual-level-form", "manual-entry", "manual-stop", "manual-target"]) {
    assert.match(html, new RegExp(`\\bid=["']${id}["']`));
  }
  for (const tool of ["pan", "hline", "trend", "rectangle", "fib", "long", "short"]) {
    assert.match(html, new RegExp(`data-tool=["']${tool}["']`));
  }
  assert.match(app, /preview_update/);
});

test("each chart shows an unambiguous next-candle action below its candles", () => {
  assert.match(app, /WHAT TO DO ON THE NEXT CANDLE/);
  assert.match(app, /BUY NEXT CANDLE/);
  assert.match(app, /WAIT · NO ACTIVE SIGNAL/);
  assert.match(app, /ACTION: \$\{signal\.side\} .*next \$\{chart\.timeframe\} candle/);
});

test("overview and selected chart use larger canvas sizes and visible zoom hints", () => {
  assert.match(css, /\.chart\{height:390px\}/);
  assert.match(css, /\.detail-canvas\{height:68vh;min-height:440px\}/);
  assert.match(css, /\.detail-dialog\{position:fixed;inset:0/);
  assert.match(css, /Scroll to zoom candles/);
});
