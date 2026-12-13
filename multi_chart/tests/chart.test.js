import test from "node:test";
import assert from "node:assert/strict";

import { bindCanvasInteractions, canvasViewport, drawCandles, resetCanvasView, zoomCanvas } from "../static/chart.js";

test("dashboard chart module exports its canvas renderer", () => {
  assert.equal(typeof drawCandles, "function");
});

test("chart renderer accepts closed history, an in-progress candle and analysis overlays", () => {
  globalThis.window = { devicePixelRatio: 1, setTimeout: globalThis.setTimeout };
  const calls = [];
  const context = new Proxy({}, {
    get(target, key) {
      if (key === "setTransform" || key === "fillRect" || key === "beginPath" || key === "moveTo" || key === "lineTo"
        || key === "stroke" || key === "setLineDash" || key === "fillText" || key === "strokeRect" || key === "closePath"
        || key === "save" || key === "restore" || key === "rect" || key === "clip" || key === "arc" || key === "fill") {
        return (...args) => calls.push([key, ...args]);
      }
      return target[key];
    },
    set(target, key, value) { target[key] = value; return true; },
  });
  const canvas = { width: 0, height: 0, getBoundingClientRect: () => ({ width: 640, height: 320 }), getContext: () => context };
  const candles = Array.from({ length: 20 }, (_, index) => ({ t: index * 60_000, o: 100 + index, h: 102 + index, l: 99 + index, c: 101 + index, v: 10 + index }));
  const indicators = { ema20: Array(20).fill(110), ema50: Array(20).fill(105), ema200: Array(20).fill(101), bb_upper: Array(20).fill(125), bb_lower: Array(20).fill(95) };
  const structure = { support: 99, resistance: 125, order_blocks: [{ side: "BUY", start: 15, low: 112, high: 114, status: "tested" }], fvgs: [{ side: "BUY", start: 16, low: 115, high: 117, status: "fresh" }], liquidity: [{ kind: "high", level: 124 }], breaks: [{ index: 18, level: 120, side: "BUY", kind: "BOS" }], sweeps: [] };
  const forming = { t: 20 * 60_000, o: 120, h: 123, l: 119, c: 122, v: 40 };
  assert.doesNotThrow(() => drawCandles(canvas, candles, forming, indicators, structure,
    { side: "BUY", entry: 120, stop_loss: 115, take_profit: 130 }, [], [
      { type: "hline", price: 112, label: "SUPPORT" },
      { type: "position", side: "BUY", entry: 120, stop_loss: 115, take_profit: 130, label: "MANUAL BUY" },
    ]));
  assert.ok(calls.some(([name]) => name === "fillRect"));
  assert.ok(calls.some(([name, text]) => name === "fillText" && String(text).includes("SUPPORT")));
  assert.ok(calls.some(([name, text]) => name === "fillText" && String(text).includes("MANUAL BUY ENTRY")));
  assert.ok(calls.some(([name, text, x]) => name === "fillText" && String(text).includes("MANUAL BUY ENTRY") && x >= canvas.width - 140),
    "annotation labels should sit in the reserved right gutter, outside the candle plot");
  assert.equal(canvas.width, 640);
  assert.equal(canvas.height, 320);
  const before = canvasViewport(canvas).visibleBars;
  assert.equal(before, 60, "default view should show fewer, larger candles");
  zoomCanvas(canvas, .5);
  assert.ok(canvasViewport(canvas).visibleBars < before);
  resetCanvasView(canvas);
  assert.equal(canvasViewport(canvas).offset, 0);
});

test("chart controls wheel zoom and drag pan over live bars", () => {
  globalThis.window = { devicePixelRatio: 1, setTimeout: globalThis.setTimeout };
  const listeners = new Map();
  const context = new Proxy({}, { get(target, key) { return target[key] ?? (() => {}); }, set(target, key, value) { target[key] = value; return true; } });
  const canvas = {
    width: 0, height: 0, dataset: {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 320 }),
    getContext: () => context,
    addEventListener: (type, listener) => listeners.set(type, listener),
    setPointerCapture: () => {},
  };
  const candles = Array.from({ length: 160 }, (_, index) => ({ t: index * 60_000, o: 100 + index, h: 102 + index, l: 99 + index, c: 101 + index, v: 10 }));
  drawCandles(canvas, candles);
  bindCanvasInteractions(canvas, { getTool: () => "pan", onRedraw: () => drawCandles(canvas, candles) });
  const beforeZoom = canvasViewport(canvas).visibleBars;
  let prevented = false;
  listeners.get("wheel")({ preventDefault: () => { prevented = true; }, clientX: 320, clientY: 100, deltaY: -1 });
  assert.equal(prevented, true);
  assert.ok(canvasViewport(canvas).visibleBars < beforeZoom);
  listeners.get("pointerdown")({ button: 0, clientX: 250, clientY: 120, pointerId: 1, stopPropagation() {} });
  listeners.get("pointermove")({ clientX: 300, clientY: 120 });
  listeners.get("pointerup")({ clientX: 300, clientY: 120, pointerId: 1, stopPropagation() {} });
  assert.ok(canvasViewport(canvas).offset > 0);
});

test("Fibonacci and long tools create chart drawings from candle prices", () => {
  globalThis.window = { devicePixelRatio: 1, setTimeout: globalThis.setTimeout };
  const listeners = new Map(), drawings = [];
  const context = new Proxy({}, { get(target, key) { return target[key] ?? (() => {}); }, set(target, key, value) { target[key] = value; return true; } });
  const canvas = {
    width: 0, height: 0, dataset: {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 320 }),
    getContext: () => context, addEventListener: (type, listener) => listeners.set(type, listener), setPointerCapture: () => {},
  };
  const candles = Array.from({ length: 80 }, (_, index) => ({ t: index * 60_000, o: 100 + index, h: 102 + index, l: 99 + index, c: 101 + index, v: 10 }));
  drawCandles(canvas, candles);
  let tool = "fib";
  bindCanvasInteractions(canvas, { getTool: () => tool, getRR: () => 2, onDraw: drawing => drawings.push(drawing), onRedraw: () => drawCandles(canvas, candles) });
  const down = (x, y) => listeners.get("pointerdown")({ button: 0, clientX: x, clientY: y, pointerId: 1, stopPropagation() {} });
  const move = (x, y) => listeners.get("pointermove")({ clientX: x, clientY: y });
  const up = (x, y) => listeners.get("pointerup")({ clientX: x, clientY: y, pointerId: 1, stopPropagation() {} });
  down(130, 180); move(420, 70); up(420, 70);
  assert.equal(drawings[0].type, "fib");
  assert.notEqual(drawings[0].p1, drawings[0].p2);
  tool = "long"; down(200, 90); up(200, 90); down(220, 180); up(220, 180);
  assert.equal(drawings[1].type, "position");
  assert.equal(drawings[1].side, "BUY");
  assert.ok(drawings[1].stop_loss < drawings[1].entry && drawings[1].entry < drawings[1].take_profit);
});
