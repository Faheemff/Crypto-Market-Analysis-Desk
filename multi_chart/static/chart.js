"use strict";

const COLORS = {
  ema20: "#42d89a", ema50: "#5ca8ff", ema200: "#bf8cff", bb: "#9aa8b8",
  demand: "#22c985", supply: "#ff6676", fvg: "#63a4ff", resistance: "#f5b84b",
  support: "#4ba9e8", volumeUp: "#25c98588", volumeDown: "#ff5c6c88",
};
const views = new WeakMap();
const boundCanvases = new WeakSet();
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

function viewFor(canvas) {
  if (!views.has(canvas)) views.set(canvas, { visibleBars: 60, offset: 0, crosshair: null, transform: null });
  return views.get(canvas);
}

function drawSeries(ctx, values, color, width, dash, xAt, yAt, start, visibleCount) {
  if (!values?.length) return;
  ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dash); ctx.beginPath();
  let begun = false;
  for (let local = 0; local < visibleCount; local++) {
    const value = values[start + local];
    if (value == null || !Number.isFinite(Number(value))) { begun = false; continue; }
    const x = xAt(local), y = yAt(Number(value));
    if (begun) ctx.lineTo(x, y); else { ctx.moveTo(x, y); begun = true; }
  }
  ctx.stroke(); ctx.setLineDash([]);
}

function nearestVisibleX(time, data, start, visibleCount, xAt) {
  let best = 0, distance = Infinity;
  for (let index = start; index < start + visibleCount; index++) {
    const nextDistance = Math.abs(data[index].t - time);
    if (nextDistance < distance) { distance = nextDistance; best = index - start; }
  }
  return xAt(best);
}

function drawUserDrawings(ctx, drawings, data, start, visibleCount, xAt, yAt, bounds, annotate) {
  ctx.save(); ctx.beginPath(); ctx.rect(bounds.left, bounds.top, bounds.width, bounds.height); ctx.clip();
  const horizontal = (price, color, label, dash = [5, 3]) => {
    if (!Number.isFinite(Number(price))) return;
    const y = yAt(Number(price)); ctx.strokeStyle = color; ctx.setLineDash(dash);
    ctx.beginPath(); ctx.moveTo(bounds.left, y); ctx.lineTo(bounds.left + bounds.width, y); ctx.stroke(); ctx.setLineDash([]);
    annotate(price, label, color, 1);
  };
  for (const item of drawings || []) {
    if (item.type === "hline") { horizontal(item.price, item.color || "#e7bb54", item.label || "LEVEL"); continue; }
    if (item.type === "position") {
      const color = item.side === "BUY" ? COLORS.demand : COLORS.supply;
      horizontal(item.entry, "#60a5fa", `${item.label || item.side} ENTRY`);
      horizontal(item.stop_loss, COLORS.supply, "SL"); horizontal(item.take_profit, COLORS.demand, "TP");
      continue;
    }
    if (!Number.isFinite(Number(item.p1)) || !Number.isFinite(Number(item.p2))) continue;
    const x1 = nearestVisibleX(Number(item.t1), data, start, visibleCount, xAt);
    const x2 = nearestVisibleX(Number(item.t2), data, start, visibleCount, xAt);
    const y1 = yAt(Number(item.p1)), y2 = yAt(Number(item.p2));
    if (item.type === "trend") {
      ctx.strokeStyle = item.color || "#f4bd50"; ctx.lineWidth = 1.5; ctx.beginPath();
      ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    } else if (item.type === "rectangle") {
      const top = Math.min(y1, y2), height = Math.max(1, Math.abs(y2 - y1));
      ctx.fillStyle = "#e7bb5418"; ctx.strokeStyle = item.color || "#e7bb54";
      ctx.fillRect(Math.min(x1, x2), top, Math.max(2, Math.abs(x2 - x1)), height);
      ctx.strokeRect(Math.min(x1, x2), top, Math.max(2, Math.abs(x2 - x1)), height);
    } else if (item.type === "fib") {
      const direction = Number(item.p2) - Number(item.p1);
      const ratios = [0, .236, .382, .5, .618, .786, 1];
      ctx.strokeStyle = item.color || "#bf8cff";
      for (const ratio of ratios) {
        const price = Number(item.p2) - direction * ratio, y = yAt(price);
        ctx.beginPath(); ctx.moveTo(Math.min(x1, x2), y); ctx.lineTo(Math.max(x1, x2), y); ctx.stroke();
        annotate(price, `FIB ${(ratio * 100).toFixed(1)}%`, ctx.strokeStyle, 8);
      }
    }
  }
  ctx.restore();
}

export function drawCandles(canvas, candles, forming, indicators = {}, structure = {}, signal = null, signalLog = [], drawings = [], preview = null) {
  const bounds = canvas.getBoundingClientRect(), ratio = globalThis.window?.devicePixelRatio || 1;
  const width = Math.max(260, bounds.width), height = Math.max(180, bounds.height);
  canvas.width = Math.floor(width * ratio); canvas.height = Math.floor(height * ratio);
  const ctx = canvas.getContext("2d"); ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.fillStyle = "#121821"; ctx.fillRect(0, 0, width, height);
  const data = [...candles];
  if (forming && (!data.length || forming.t > data.at(-1).t)) data.push({ ...forming, live: true });
  if (data.length < 2) { ctx.fillStyle = "#91a0b3"; ctx.font = "12px system-ui"; ctx.fillText("Loading candle history…", 16, 28); return; }

  const view = viewFor(canvas); view.offset = clamp(view.offset, 0, Math.max(0, data.length - Math.min(view.visibleBars, data.length)));
  const end = data.length - view.offset, visibleCount = Math.max(2, Math.min(view.visibleBars, end));
  const start = Math.max(0, end - visibleCount), visible = data.slice(start, end);
  const left = 78, right = Math.min(150, Math.max(104, Math.round(width * .22))), top = 22, bottom = 48, priceBottom = height - bottom - 18;
  const volumeTop = priceBottom + 5, volumeBottom = height - 19, chartW = width - left - right;
  const chartH = priceBottom - top, step = chartW / visible.length;
  const xAt = index => left + step * (index + .5);
  const annotations = [];
  const annotate = (price, label, color, priority = 5) => {
    if (!Number.isFinite(Number(price))) return;
    const y = yAt(Number(price));
    if (y >= top - 10 && y <= priceBottom + 10) annotations.push({ y, label, price: Number(price), color, priority });
  };
  const rawValues = visible.flatMap(bar => [bar.h, bar.l]);
  for (const key of ["ema20", "ema50", "ema200", "bb_upper", "bb_lower"]) {
    const values = indicators[key] || [];
    for (let index = start; index < end; index++) if (Number.isFinite(Number(values[index]))) rawValues.push(Number(values[index]));
  }
  const initialMin = Math.min(...rawValues), initialMax = Math.max(...rawValues);
  const initialSpan = Math.max(initialMax - initialMin, Math.abs(initialMax) * .0001, 1e-9);
  for (const price of [signal?.entry, signal?.stop_loss, signal?.take_profit, preview?.entry, preview?.stop_loss, preview?.take_profit, ...(drawings || []).flatMap(item => [item.price, item.entry, item.stop_loss, item.take_profit, item.p1, item.p2])]) {
    if (price !== null && price !== undefined && price !== "" && Number.isFinite(Number(price))
      && Number(price) >= initialMin - initialSpan && Number(price) <= initialMax + initialSpan) rawValues.push(Number(price));
  }
  const minRaw = Math.min(...rawValues), maxRaw = Math.max(...rawValues);
  const range = Math.max(maxRaw - minRaw, Math.abs(maxRaw) * .0001, 1e-9), lower = minRaw - range * .1, upper = maxRaw + range * .1;
  const yAt = price => top + (upper - price) / (upper - lower) * chartH;
  view.transform = { width, height, left, right, top, priceBottom, volumeTop, volumeBottom, chartW, chartH, step, start, end, visibleCount, lower, upper, data };

  ctx.font = "11px ui-monospace,monospace"; ctx.textAlign = "right"; ctx.fillStyle = "#c0cad7";
  for (let tick = 0; tick <= 4; tick++) {
    const yy = top + chartH * tick / 4, price = upper - (upper - lower) * tick / 4;
    ctx.strokeStyle = "#27313e"; ctx.beginPath(); ctx.moveTo(left, yy); ctx.lineTo(width - right, yy); ctx.stroke();
    ctx.fillText(price.toLocaleString(undefined, { maximumFractionDigits: 6 }), left - 5, yy + 3);
  }
  const drawZone = (zone, color, label, labelColor) => {
    if (!Number.isFinite(Number(zone.low)) || !Number.isFinite(Number(zone.high)) || zone.high < lower || zone.low > upper) return;
    const rawIndex = Math.max(0, Number(zone.start) || 0), local = clamp(rawIndex - start, 0, visibleCount - 1);
    const x0 = rawIndex < start ? left : xAt(local) - step / 2, y0 = yAt(zone.high), y1 = yAt(zone.low);
    ctx.fillStyle = color; ctx.fillRect(x0, y0, width - right - x0, Math.max(2, y1 - y0));
    annotate(zone.high, `${label}${zone.status ? ` · ${zone.status}` : ""}`, labelColor, label === "FVG" ? 7 : 6);
  };
  (structure.order_blocks || []).forEach(zone => drawZone(zone, zone.side === "BUY" ? "#22c98520" : "#ff667620", zone.side === "BUY" ? "DEMAND OB" : "SUPPLY OB", zone.side === "BUY" ? COLORS.demand : COLORS.supply));
  (structure.fvgs || []).filter(zone => zone.status !== "filled").forEach(zone => drawZone(zone, "#63a4ff1b", "FVG", COLORS.fvg));
  for (const [level, color, label] of [[structure.resistance, COLORS.resistance, "RESISTANCE"], [structure.support, COLORS.support, "SUPPORT"]]) {
    if (!Number.isFinite(Number(level))) continue;
    const yy = yAt(Number(level)); ctx.strokeStyle = color; ctx.setLineDash([5, 4]); ctx.beginPath(); ctx.moveTo(left, yy); ctx.lineTo(width - right, yy); ctx.stroke(); ctx.setLineDash([]);
    annotate(level, label, color, 3);
  }
  (structure.liquidity || []).forEach(pool => {
    if (pool.level < lower || pool.level > upper) return;
    const yy = yAt(pool.level); ctx.strokeStyle = pool.kind === "high" ? "#dfa942" : "#38a3d9"; ctx.setLineDash([2, 4]);
    ctx.beginPath(); ctx.moveTo(left, yy); ctx.lineTo(width - right, yy); ctx.stroke(); ctx.setLineDash([]);
    annotate(pool.level, pool.kind === "high" ? "EQH LIQ" : "EQL LIQ", ctx.strokeStyle, 4);
  });

  const candleWidth = Math.max(3, Math.min(14, step * .82));
  visible.forEach((bar, index) => {
    const color = bar.c >= bar.o ? "#25c985" : "#ff5c6c", cx = xAt(index);
    ctx.strokeStyle = color; ctx.fillStyle = color; ctx.beginPath(); ctx.moveTo(cx, yAt(bar.h)); ctx.lineTo(cx, yAt(bar.l)); ctx.stroke();
    ctx.fillRect(cx - candleWidth / 2, Math.min(yAt(bar.o), yAt(bar.c)), candleWidth, Math.max(1, Math.abs(yAt(bar.o) - yAt(bar.c))));
    if (bar.live) { ctx.strokeStyle = "#f4bd50"; ctx.setLineDash([3, 3]); ctx.strokeRect(cx - candleWidth, top, 2 * candleWidth, chartH); ctx.setLineDash([]); }
  });
  drawSeries(ctx, indicators.bb_upper, COLORS.bb, 1, [3, 4], xAt, yAt, start, visibleCount);
  drawSeries(ctx, indicators.bb_lower, COLORS.bb, 1, [3, 4], xAt, yAt, start, visibleCount);
  drawSeries(ctx, indicators.ema20, COLORS.ema20, 1.2, [], xAt, yAt, start, visibleCount);
  drawSeries(ctx, indicators.ema50, COLORS.ema50, 1.2, [], xAt, yAt, start, visibleCount);
  drawSeries(ctx, indicators.ema200, COLORS.ema200, 1.5, [], xAt, yAt, start, visibleCount);
  (structure.breaks || []).filter(item => item.index >= start && item.index < end).forEach(item => {
    const color = item.side === "BUY" ? COLORS.demand : COLORS.supply, x = xAt(item.index - start), y = yAt(item.level);
    ctx.fillStyle = color; ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fill();
    annotate(item.level, item.kind, color, 5);
  });
  (structure.sweeps || []).forEach(item => {
    const price = Number(item.wick); if (!Number.isFinite(price) || price < lower || price > upper) return;
    const color = item.side === "BUY" ? COLORS.demand : COLORS.supply;
    annotate(price, item.side === "BUY" ? "LOW SWEEP" : "HIGH SWEEP", color, 4);
  });
  (signalLog || []).forEach(item => {
    if (!["BUY", "SELL"].includes(item.side)) return;
    const local = visible.findIndex(bar => bar.t === item.candle_ts); if (local < 0) return;
    const bar = visible[local], cx = xAt(local), anchor = item.side === "BUY" ? yAt(bar.l) + 9 : yAt(bar.h) - 9;
      ctx.fillStyle = item.side === "BUY" ? COLORS.demand : COLORS.supply; ctx.beginPath();
    if (item.side === "BUY") { ctx.moveTo(cx, anchor - 8); ctx.lineTo(cx - 7, anchor + 4); ctx.lineTo(cx + 7, anchor + 4); }
    else { ctx.moveTo(cx, anchor + 8); ctx.lineTo(cx - 7, anchor - 4); ctx.lineTo(cx + 7, anchor - 4); }
    ctx.closePath(); ctx.fill();
    annotate(item.side === "BUY" ? bar.l : bar.h, `${item.side} SIGNAL`, item.side === "BUY" ? COLORS.demand : COLORS.supply, 0);
  });
  if (signal && ["BUY", "SELL"].includes(signal.side)) {
    const line = (price, color, label) => {
      if (!Number.isFinite(Number(price)) || price < lower || price > upper) return;
      const yy = yAt(Number(price)); ctx.strokeStyle = color; ctx.setLineDash([5, 3]); ctx.beginPath(); ctx.moveTo(left, yy); ctx.lineTo(width - right, yy); ctx.stroke(); ctx.setLineDash([]);
      annotate(price, label, color, label === "ENTRY" || label === "SL" || label === "TP" ? 0 : 1);
    };
    line(signal.entry, "#60a5fa", "ENTRY"); line(signal.stop_loss, "#ff5c6c", "SL"); line(signal.take_profit, "#25c985", "TP");
  }
  if (preview && ["BUY", "SELL"].includes(preview.side)) {
    const line = (price, color, label) => {
      if (price === null || price === undefined || !Number.isFinite(Number(price)) || price < lower || price > upper) return;
      const yy = yAt(Number(price)); ctx.strokeStyle = color; ctx.setLineDash([2, 5]); ctx.beginPath();
      ctx.moveTo(left, yy); ctx.lineTo(width - right, yy); ctx.stroke(); ctx.setLineDash([]);
      annotate(price, label.replace("PREVIEW ", "LIVE "), color, 1);
    };
    line(preview.entry, "#f4bd50", "PREVIEW ENTRY");
    line(preview.stop_loss, "#ff96a0", "PREVIEW SL");
    line(preview.take_profit, "#8ee1b9", "PREVIEW TP");
  }
  drawUserDrawings(ctx, drawings, data, start, visibleCount, xAt, yAt, { left, top, width: chartW, height: chartH }, annotate);

  const latest = visible.at(-1), liveY = yAt(latest.c); ctx.strokeStyle = "#d5dee9"; ctx.setLineDash([4, 3]);
  ctx.beginPath(); ctx.moveTo(left, liveY); ctx.lineTo(width - right, liveY); ctx.stroke(); ctx.setLineDash([]);
  annotate(latest.c, "LIVE PRICE", "#ffffff", 2);
  const maxVolume = Math.max(...visible.map(bar => bar.v), 1);
  visible.forEach((bar, index) => {
    const barHeight = Math.max(1, bar.v / maxVolume * (volumeBottom - volumeTop));
    ctx.fillStyle = bar.c >= bar.o ? COLORS.volumeUp : COLORS.volumeDown; ctx.fillRect(xAt(index) - candleWidth / 2, volumeBottom - barHeight, candleWidth, barHeight);
  });
  ctx.fillStyle = "#b2becc"; ctx.textAlign = "left"; ctx.font = "10px system-ui"; ctx.fillText("VOLUME", left, volumeTop - 3);
  ctx.textAlign = "center"; const labelCount = Math.min(5, visible.length);
  for (let index = 0; index < labelCount; index++) {
    const local = Math.round(index * (visible.length - 1) / Math.max(1, labelCount - 1)), date = new Date(visible[local].t);
    ctx.fillText(date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", timeZone: "UTC" }), xAt(local), height - 4);
  }
  drawAnnotationTags(ctx, annotations, { width, right, top, bottom: priceBottom, chartH });
  if (view.crosshair) drawCrosshair(ctx, view.crosshair, visible, xAt, yAt, { left, right, top, width, height, priceBottom, lower, upper });
}

function drawAnnotationTags(ctx, annotations, { width, right, top, bottom, chartH }) {
  const rowHeight = 26, minY = top + 12, maxY = bottom - 12;
  const maxTags = Math.max(3, Math.floor(Math.max(0, chartH - 24) / rowHeight));
  const selected = [...annotations]
    .sort((a, b) => a.priority - b.priority || a.y - b.y)
    .slice(0, maxTags)
    .sort((a, b) => a.y - b.y);
  if (!selected.length) return;
  const gap = Math.min(rowHeight, Math.max(14, (maxY - minY) / Math.max(1, selected.length - 1)));
  const rows = selected.map(item => clamp(item.y, minY, maxY));
  for (let index = 1; index < rows.length; index++) rows[index] = Math.max(rows[index], rows[index - 1] + gap);
  const overflow = rows.at(-1) - maxY;
  if (overflow > 0) for (let index = 0; index < rows.length; index++) rows[index] -= overflow;
  const underflow = minY - rows[0];
  if (underflow > 0) for (let index = 0; index < rows.length; index++) rows[index] += underflow;

  const tagX = width - right + 4, tagWidth = right - 8;
  selected.forEach((item, index) => {
    const centerY = rows[index], tagY = centerY - 11;
    ctx.strokeStyle = item.color; ctx.lineWidth = 1; ctx.beginPath();
    ctx.moveTo(width - right, item.y); ctx.lineTo(tagX, centerY); ctx.stroke();
    ctx.fillStyle = "#0b1119"; ctx.fillRect(tagX, tagY, tagWidth, 22);
    ctx.strokeStyle = item.color; ctx.strokeRect(tagX, tagY, tagWidth, 22);
    ctx.fillStyle = item.color; ctx.textAlign = "left"; ctx.font = "bold 10px system-ui";
    ctx.fillText(item.label, tagX + 4, centerY - 1, tagWidth - 8);
    ctx.fillStyle = "#ffffff"; ctx.font = "10px ui-monospace,monospace";
    ctx.fillText(item.price.toLocaleString(undefined, { maximumFractionDigits: 6 }), tagX + 4, centerY + 9, tagWidth - 8);
  });
}

function drawCrosshair(ctx, point, visible, xAt, yAt, box) {
  const local = clamp(Math.floor((point.x - box.left) / ((box.width - box.left - box.right) / visible.length)), 0, visible.length - 1);
  const candle = visible[local], x = xAt(local), y = clamp(point.y, box.top, box.priceBottom);
  ctx.strokeStyle = "#cbd5e188"; ctx.setLineDash([3, 4]); ctx.beginPath(); ctx.moveTo(x, box.top); ctx.lineTo(x, box.height - 19); ctx.moveTo(box.left, y); ctx.lineTo(box.width - box.right, y); ctx.stroke(); ctx.setLineDash([]);
  const stamp = new Date(candle.t).toLocaleString(), line1 = `${stamp} · O ${candle.o} · H ${candle.h}`, line2 = `L ${candle.l} · C ${candle.c} · V ${candle.v}`;
  ctx.font = "10px ui-monospace,monospace";
  const textWidth = Math.max(ctx.measureText?.(line1)?.width || line1.length * 6, ctx.measureText?.(line2)?.width || line2.length * 6);
  ctx.fillStyle = "#0b1119ed"; ctx.fillRect(box.left + 3, box.top + 2, Math.min(box.width - 12, textWidth + 14), 34);
  ctx.fillStyle = "#ffffff"; ctx.textAlign = "left"; ctx.font = "10px ui-monospace,monospace";
  ctx.fillText(line1, box.left + 8, box.top + 15); ctx.fillText(line2, box.left + 8, box.top + 29);
}

function eventPoint(canvas, event) {
  const rect = canvas.getBoundingClientRect(), view = viewFor(canvas), transform = view.transform;
  if (!transform) return null;
  const x = (event.clientX - rect.left) * transform.width / rect.width, y = (event.clientY - rect.top) * transform.height / rect.height;
  const local = clamp(Math.floor((x - transform.left) / transform.step), 0, transform.visibleCount - 1);
  const index = transform.start + local, bar = transform.data[index];
  return { x, y, time: bar.t, price: transform.upper - (y - transform.top) / transform.chartH * (transform.upper - transform.lower), index };
}

export function bindCanvasInteractions(canvas, handlers = {}) {
  if (boundCanvases.has(canvas)) return;
  boundCanvases.add(canvas); const view = viewFor(canvas);
  let drag = null, anchor = null, pendingPosition = null;
  const redraw = () => handlers.onRedraw?.();
  canvas.addEventListener("wheel", event => {
    event.preventDefault(); const transform = view.transform; if (!transform) return;
    const rect = canvas.getBoundingClientRect(), pointerX = (event.clientX - rect.left) * transform.width / rect.width;
    const fraction = clamp((pointerX - transform.left) / transform.chartW, 0, 1);
    const oldCount = view.visibleBars, anchorIndex = transform.start + fraction * transform.visibleCount;
    const factor = event.deltaY < 0 ? .84 : 1.19;
    view.visibleBars = clamp(Math.round(oldCount * factor), 15, Math.min(500, transform.data.length));
    const newStart = anchorIndex - fraction * view.visibleBars;
    view.offset = clamp(Math.round(transform.data.length - (newStart + view.visibleBars)), 0, Math.max(0, transform.data.length - view.visibleBars));
    redraw();
  }, { passive: false });
  canvas.addEventListener("pointerdown", event => {
    event.stopPropagation(); if (event.button !== 0) return;
    const point = eventPoint(canvas, event); if (!point) return;
    const tool = handlers.getTool?.() || "pan";
    if (tool === "pan") drag = { x: event.clientX, offset: view.offset, distance: 0 };
    else if (tool === "long" || tool === "short") {
      canvas.dataset.dragged = "true";
      if (!pendingPosition || pendingPosition.tool !== tool) pendingPosition = { tool, entry: point.price };
      else {
        const rr = Number(handlers.getRR?.() || 2), stop = point.price, entry = pendingPosition.entry;
        const valid = tool === "long" ? stop < entry : stop > entry;
        if (valid) handlers.onDraw?.({ type: "position", side: tool === "long" ? "BUY" : "SELL", entry,
          stop_loss: stop, take_profit: tool === "long" ? entry + (entry - stop) * rr : entry - (stop - entry) * rr,
          label: `MANUAL ${tool.toUpperCase()}`, rr, created_at: Date.now() });
        pendingPosition = null;
      }
    } else { anchor = { ...point, tool }; canvas.dataset.dragged = "true"; }
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    const point = eventPoint(canvas, event); if (!point) return;
    if (drag) {
      drag.distance = Math.max(drag.distance, Math.abs(event.clientX - drag.x));
      if (drag.distance > 3) canvas.dataset.dragged = "true";
      const step = view.transform?.step || 1, delta = (event.clientX - drag.x) * view.transform.width / canvas.getBoundingClientRect().width / step;
      view.offset = clamp(Math.round(drag.offset + delta), 0, Math.max(0, view.transform.data.length - view.visibleBars));
    }
    view.crosshair = { x: point.x, y: point.y };
    if (anchor) view.previewPoint = point;
    handlers.onCursor?.(point);
    redraw();
  });
  canvas.addEventListener("pointerup", event => {
    event.stopPropagation();
    const point = eventPoint(canvas, event);
    if (drag) { drag = null; window.setTimeout(() => { canvas.dataset.dragged = "false"; }, 0); }
    if (anchor && point) {
      const initial = anchor; anchor = null; view.previewPoint = null;
      if (initial.tool === "hline") handlers.onDraw?.({ type: "hline", price: point.price, label: "LEVEL", created_at: Date.now() });
      else if (initial.tool === "trend") handlers.onDraw?.({ type: "trend", t1: initial.time, p1: initial.price, t2: point.time, p2: point.price, created_at: Date.now() });
      else if (initial.tool === "rectangle") handlers.onDraw?.({ type: "rectangle", t1: initial.time, p1: initial.price, t2: point.time, p2: point.price, created_at: Date.now() });
      else if (initial.tool === "fib") handlers.onDraw?.({ type: "fib", t1: initial.time, p1: initial.price, t2: point.time, p2: point.price, created_at: Date.now() });
    }
    if ((handlers.getTool?.() || "pan") !== "pan") window.setTimeout(() => { canvas.dataset.dragged = "false"; }, 0);
    redraw();
  });
  canvas.addEventListener("pointerleave", () => { if (!drag) { view.crosshair = null; handlers.onCursor?.(null); redraw(); } });
}

export function zoomCanvas(canvas, factor) {
  const view = viewFor(canvas), transform = view.transform; if (!transform) return;
  const center = transform.start + transform.visibleCount / 2, oldCount = view.visibleBars;
  view.visibleBars = clamp(Math.round(oldCount * factor), 15, Math.min(500, transform.data.length));
  const start = center - view.visibleBars / 2;
  view.offset = clamp(Math.round(transform.data.length - (start + view.visibleBars)), 0, Math.max(0, transform.data.length - view.visibleBars));
}

export function resetCanvasView(canvas) {
  const view = viewFor(canvas); view.visibleBars = 100; view.offset = 0; view.crosshair = null;
}

export function canvasViewport(canvas) {
  const view = viewFor(canvas);
  return { visibleBars: view.visibleBars, offset: view.offset };
}
