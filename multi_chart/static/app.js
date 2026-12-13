"use strict";

import { bindCanvasInteractions, drawCandles, resetCanvasView, zoomCanvas } from "./chart.js";

const chartRoot = document.querySelector("#chart-grid");
const chartMap = new Map();
let socket = null;
let retryMs = 500;
let maxCharts = 12;
let allMarkets = [];
let selectedChartId = null;
let backtestForChart = null;
let audioContext = null;
let activeTool = "pan";
const drawingStoreKey = "signal-desk-drawings-v1";
let drawingStore = readDrawingStore();

const detailDialog = document.querySelector("#chart-detail");

function byId(id) { return document.getElementById(id); }
function readDrawingStore() {
  try { const value = JSON.parse(localStorage.getItem(drawingStoreKey) || "{}"); return value && typeof value === "object" ? value : {}; }
  catch { return {}; }
}
function drawingsFor(id) { return Array.isArray(drawingStore[id]) ? drawingStore[id] : []; }
function persistDrawings() { try { localStorage.setItem(drawingStoreKey, JSON.stringify(drawingStore)); } catch { byId("form-note").textContent = "Browser storage is full; drawing was not saved."; } }
function appendDrawing(id, drawing) { drawingStore[id] = [...drawingsFor(id), drawing].slice(-100); persistDrawings(); refreshChart(id); }
function activeCanvas(id) { return selectedChartId === id && detailDialog.open ? byId("detail-canvas") : chartRoot.querySelector(`[data-chart-id="${CSS.escape(id)}"] canvas`); }
function refreshChart(id) {
  const chart = chartMap.get(id); if (!chart) return;
  drawCard(chart);
  if (selectedChartId === id && detailDialog.open) drawDetailCanvas(chart);
}
function bindCanvas(canvas, id, detail = false) {
  bindCanvasInteractions(canvas, {
    getTool: () => detail && selectedChartId && detailDialog.open ? activeTool : "pan",
    getRR: () => Number(byId("drawing-rr")?.value || 2),
    onDraw: drawing => appendDrawing(detail ? selectedChartId : id, drawing),
    onCursor: point => {
      if (detail && selectedChartId && detailDialog.open) {
        byId("cursor-readout").textContent = point
          ? `${new Date(point.time).toLocaleString()} · price ${display(point.price, 6)}`
          : "Move the cursor over a candle for OHLCV details";
      }
    },
    onRedraw: () => {
      const chart = chartMap.get(detail ? selectedChartId : id); if (!chart) return;
      drawCandles(canvas, chart.candles || [], chart.forming || null, chart.indicators || {}, chart.structure || {},
        chart.active_plan || null, chart.signal_log || [], drawingsFor(chart.id), chart.preview || null);
    },
  });
}
function display(value, digits = 3) {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed.toLocaleString(undefined, { maximumFractionDigits: digits }) : String(value);
}
function setConnection(value) {
  const node = byId("connection-status");
  node.textContent = String(value).toUpperCase();
  node.classList.toggle("online", value === "live");
}
function emptyCell(row, columns, text) {
  const cell = document.createElement("td");
  cell.colSpan = columns;
  cell.className = "empty-state";
  cell.textContent = text;
  row.append(cell);
  return row;
}

function ensureCard(chart) {
  let card = chartRoot.querySelector(`[data-chart-id="${CSS.escape(chart.id)}"]`);
  if (card) return card;
  card = document.createElement("article");
  card.className = "chart-card";
  card.dataset.chartId = chart.id;

  const title = document.createElement("div"); title.className = "chart-title";
  const heading = document.createElement("div");
  const name = document.createElement("strong"); name.className = "chart-name";
  const sub = document.createElement("span"); sub.className = "chart-sub";
  heading.append(name, sub);
  const controls = document.createElement("div"); controls.className = "title-controls";
  const trend = document.createElement("span"); trend.className = "trend-badge";
  const price = document.createElement("span"); price.className = "price-badge";
  const remove = document.createElement("button"); remove.className = "remove-chart"; remove.type = "button"; remove.textContent = "×"; remove.title = "Remove chart";
  controls.append(trend, price, remove); title.append(heading, controls);

  const chartActions = document.createElement("div"); chartActions.className = "mini-chart-actions";
  for (const [action, label, title] of [["zoom-out", "−", "Zoom out"], ["zoom-in", "+", "Zoom in"], ["reset", "Reset", "Reset zoom"]]) {
    const button = document.createElement("button"); button.type = "button"; button.dataset.viewAction = action; button.textContent = label; button.title = title;
    button.addEventListener("click", event => {
      event.stopPropagation(); const target = activeCanvas(chart.id); if (!target) return;
      if (action === "zoom-in") zoomCanvas(target, .8); else if (action === "zoom-out") zoomCanvas(target, 1.25); else resetCanvasView(target);
      refreshChart(chart.id);
    }); chartActions.append(button);
  }
  const canvas = document.createElement("canvas"); canvas.className = "chart"; canvas.setAttribute("aria-label", "Live candlestick chart");
  bindCanvas(canvas, chart.id);
  const metrics = document.createElement("div"); metrics.className = "indicator-row";
  const decisionBox = document.createElement("section"); decisionBox.className = "signal-box confirmed-box";
  const decisionHeading = document.createElement("div"); decisionHeading.className = "decision-heading"; decisionHeading.textContent = "WHAT TO DO ON THE NEXT CANDLE";
  const decisionTop = document.createElement("div"); decisionTop.className = "signal-top";
  const decisionSide = document.createElement("b"); decisionSide.className = "signal-side decision-side";
  const decisionScore = document.createElement("span"); decisionScore.className = "signal-score decision-score";
  decisionTop.append(decisionSide, decisionScore);
  const decisionPlan = document.createElement("div"); decisionPlan.className = "signal-plan decision-plan";
  const decisionReasons = document.createElement("ul"); decisionReasons.className = "signal-reasons decision-reasons";
  decisionBox.append(decisionHeading, decisionTop, decisionPlan, decisionReasons);
  const previewBox = document.createElement("section"); previewBox.className = "signal-box preview-box";
  const previewTop = document.createElement("div"); previewTop.className = "signal-top";
  const previewSide = document.createElement("b"); previewSide.className = "signal-side preview-side";
  const previewScore = document.createElement("span"); previewScore.className = "signal-score preview-score";
  previewTop.append(previewSide, previewScore);
  const previewPlan = document.createElement("div"); previewPlan.className = "signal-plan preview-plan";
  const previewReasons = document.createElement("ul"); previewReasons.className = "signal-reasons preview-reasons";
  previewBox.append(previewTop, previewPlan, previewReasons);
  const confirmedLine = document.createElement("div"); confirmedLine.className = "confirmed-line";
  const stats = document.createElement("div"); stats.className = "chart-mini-stats";
  card.append(title, chartActions, canvas, metrics, decisionBox, previewBox, confirmedLine, stats);
  chartRoot.append(card);
  remove.addEventListener("click", event => { event.stopPropagation(); void removeChart(chart.id); });
  card.addEventListener("click", event => {
    if (event.target.closest("button")) return;
    if (event.target.closest("canvas") && event.target.closest("canvas").dataset.dragged === "true") return;
    openDetail(chart.id);
  });
  return card;
}

function drawCard(chart) {
  const card = ensureCard(chart);
  card.classList.toggle("is-active-buy", chart.active_plan?.side === "BUY");
  card.classList.toggle("is-active-sell", chart.active_plan?.side === "SELL");
  card.querySelector(".chart-name").textContent = `${chart.display_symbol || chart.symbol} | ${chart.timeframe}`;
  card.querySelector(".chart-sub").textContent = `${chart.source || "MARKET"} · ${chart.fresh ? "LIVE" : "STALE / RECONNECTING"} · ${chart.higher_timeframe || "HTF"} ${chart.higher_trend || "RANGE"}`;
  const trend = card.querySelector(".trend-badge");
  trend.textContent = chart.trend || "RANGE";
  trend.dataset.trend = String(chart.trend || "RANGE").toLowerCase();
  card.querySelector(".price-badge").textContent = display(chart.price, 6);
  drawCandles(card.querySelector("canvas"), chart.candles || [], chart.forming || null,
    chart.indicators || {}, chart.structure || {}, chart.active_plan || null, chart.signal_log || [], drawingsFor(chart.id), chart.preview || null);

  const values = chart.indicators || {};
  const metrics = card.querySelector(".indicator-row"); metrics.replaceChildren();
  for (const [label, value] of [["EMA20", values.ema20?.at(-1)], ["EMA50", values.ema50?.at(-1)],
    ["EMA200", values.ema200?.at(-1)], ["RSI14", values.rsi14?.at(-1)],
    ["MACD", values.macd?.at(-1)], ["ATR14", values.atr14?.at(-1)]]) {
    const chip = document.createElement("span"); chip.textContent = `${label} ${display(value)}`; metrics.append(chip);
  }

  const signal = chart.signal || { side: "WAIT", score: 0, reasons: ["Waiting for a candle-close decision"] };
  const decisionSide = card.querySelector(".decision-side");
  const signalLive = ["BUY", "SELL"].includes(signal.side) && chart.signal_active;
  card.querySelector(".confirmed-box").dataset.side = signalLive ? signal.side.toLowerCase() : "wait";
  decisionSide.textContent = signalLive ? (signal.side === "BUY" ? "BUY NEXT CANDLE" : "SELL NEXT CANDLE") : "WAIT · NO ACTIVE SIGNAL";
  decisionSide.dataset.side = signalLive ? signal.side.toLowerCase() : "wait";
  card.querySelector(".decision-score").textContent = `${signalLive ? "CONFIRMED" : "LAST DECISION"} · ${signal.score ?? 0}/100`;
  card.querySelector(".decision-plan").textContent = signalLive
    ? `ACTION: ${signal.side} ${chart.display_symbol || chart.symbol} on the next ${chart.timeframe} candle · Entry ${display(signal.entry, 6)} · SL ${display(signal.stop_loss, 6)} · TP ${display(signal.take_profit, 6)} · R:R 1:${display(signal.rr, 2)}`
    : ["BUY", "SELL"].includes(signal.side) ? `WAIT — the last ${signal.side} signal expired. No active trade for the next candle.`
      : `WAIT — no approved ${chart.display_symbol || chart.symbol} ${chart.timeframe} entry. ${signal.reasons?.[0] || "Entry and risk rules did not pass"}`;
  const decisionReasons = card.querySelector(".decision-reasons"); decisionReasons.replaceChildren();
  for (const reason of (signal.reasons || []).slice(0, 3)) { const item = document.createElement("li"); item.textContent = reason; decisionReasons.append(item); }
  const preview = chart.preview || { side: "WAIT", score: 0, reasons: ["Waiting for the live preview scan"] };
  card.classList.toggle("preview-buy", preview.side === "BUY"); card.classList.toggle("preview-sell", preview.side === "SELL");
  const sideNode = card.querySelector(".preview-side"); sideNode.textContent = preview.side; sideNode.dataset.side = String(preview.side).toLowerCase();
  card.querySelector(".preview-score").textContent = `PROVISIONAL · ${preview.score ?? 0}/100 · ${preview.as_of ? new Date(preview.as_of).toLocaleTimeString() : "scanning"}`;
  card.querySelector(".preview-plan").textContent = ["BUY", "SELL"].includes(preview.side)
    ? `IF THIS CANDLE CLOSES NOW → NEXT ${chart.timeframe} · Entry ${display(preview.entry, 6)} · SL ${display(preview.stop_loss, 6)} · TP ${display(preview.take_profit, 6)} · R:R 1:${display(preview.rr, 2)}`
    : `WAIT · ${preview.reasons?.[0] || "No provisional entry passed the rule checks"}`;
  const reasons = card.querySelector(".preview-reasons"); reasons.replaceChildren();
  for (const reason of (preview.reasons || []).slice(0, 3)) { const item = document.createElement("li"); item.textContent = reason; reasons.append(item); }
  card.querySelector(".confirmed-line").textContent = signal
    ? `LAST CLOSED CANDLE · ${signal.side} · ${signal.score ?? 0}/100${signal.side !== "WAIT" && !chart.signal_active ? " · window ended" : ""}`
    : "LAST CLOSED CANDLE · waiting for first signal";
  const stats = chart.stats || {};
  card.querySelector(".chart-mini-stats").textContent = `${stats.signal_count || 0} signals · Win ${stats.win_rate == null ? "—" : `${display(stats.win_rate, 1)}%`} · avg result ${stats.avg_rr == null ? "—" : `${display(stats.avg_rr, 2)}R`}`;
}

function renderSummary() {
  const rows = byId("summary-rows"); rows.replaceChildren();
  byId("watch-count").textContent = String(chartMap.size);
  if (!chartMap.size) { rows.append(emptyCell(document.createElement("tr"), 4, "No charts are open")); return; }
  for (const chart of chartMap.values()) {
    const row = document.createElement("tr");
    const signal = chart.signal;
    if (chart.signal_active && signal?.side === "BUY") row.className = "active-buy";
    if (chart.signal_active && signal?.side === "SELL") row.className = "active-sell";
    const market = document.createElement("td"); market.textContent = `${chart.display_symbol || chart.symbol} ${chart.timeframe}`;
    const trend = document.createElement("td"); trend.textContent = chart.trend || "RANGE";
    const side = signal?.side || "WAIT";
    const action = document.createElement("td"); action.className = `summary-side ${side.toLowerCase()}`;
    action.textContent = ["BUY", "SELL"].includes(side) ? `${side}${chart.signal_active ? " · NEXT" : " · CLOSED"}` : "WAIT · NEXT";
    const score = document.createElement("td"); score.textContent = `${signal?.score ?? 0}/100`;
    row.append(market, trend, action, score); row.addEventListener("click", () => openDetail(chart.id)); rows.append(row);
  }
}

function upsert(chart) { chartMap.set(chart.id, chart); drawCard(chart); renderSummary(); syncForm(); if (selectedChartId === chart.id && detailDialog.open) renderDetail(chart); }
function syncForm() {
  const button = document.querySelector("#add-chart button"), note = byId("form-note");
  button.disabled = chartMap.size >= maxCharts;
  note.textContent = chartMap.size >= maxCharts ? `Maximum ${maxCharts} charts reached` : `${chartMap.size}/${maxCharts} charts · Binance crypto and Biquote Forex`;
}

async function addChart(event) {
  event.preventDefault();
  const button = document.querySelector("#add-chart button"), note = byId("form-note"); button.disabled = true; note.textContent = "Loading 500 candles…";
  try {
    const response = await fetch("/api/charts", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol: byId("symbol-input").value.trim().toUpperCase(), timeframe: byId("timeframe-input").value }) });
    const data = await response.json(); if (!response.ok) throw new Error(data.error || "Could not add chart");
    upsert(data); byId("symbol-input").value = ""; note.textContent = "Chart added · live stream connecting";
  } catch (error) { note.textContent = error.message; } finally { syncForm(); }
}

async function removeChart(id) {
  try {
    const response = await fetch(`/api/charts/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!response.ok) throw new Error("Could not remove chart");
    chartMap.delete(id); chartRoot.querySelector(`[data-chart-id="${CSS.escape(id)}"]`)?.remove();
    if (selectedChartId === id) { selectedChartId = null; detailDialog.close(); }
    renderSummary(); syncForm();
  } catch (error) { byId("form-note").textContent = error.message; }
}

function statCard(label, value) {
  const card = document.createElement("div"); card.className = "detail-stat";
  const heading = document.createElement("span"); heading.textContent = label;
  const amount = document.createElement("strong"); amount.textContent = value;
  card.append(heading, amount); return card;
}

function renderDetail(chart) {
  byId("detail-title").textContent = `${chart.display_symbol || chart.symbol} | ${chart.timeframe} · ${chart.source || "MARKET"} · ${chart.trend || "RANGE"}`;
  const signal = chart.signal || { side: "WAIT", score: 0, reasons: ["No signal decision yet"] };
  const active = ["BUY", "SELL"].includes(signal.side) && chart.signal_active;
  const signalBox = byId("detail-signal"); signalBox.dataset.side = active ? String(signal.side).toLowerCase() : "wait"; signalBox.replaceChildren();
  const badge = document.createElement("span"); badge.className = `decision-chip ${active ? String(signal.side).toLowerCase() : "wait"}`; badge.textContent = active ? (signal.side === "BUY" ? "BUY NEXT CANDLE" : "SELL NEXT CANDLE") : "WAIT · NO ACTIVE SIGNAL";
  const score = document.createElement("span"); score.className = "signal-score"; score.textContent = ` · ${active ? "CONFIRMED" : "LAST DECISION"} rule score ${signal.score ?? 0}/100 · ${chart.higher_timeframe} ${chart.higher_trend}`;
  signalBox.append(badge, score);
  const plan = document.createElement("div"); plan.className = "detail-plan";
  plan.textContent = active
    ? `ACTION: ${signal.side} ${chart.display_symbol || chart.symbol} on the next ${chart.timeframe} candle · Entry ${display(signal.entry, 6)} · SL ${display(signal.stop_loss, 6)} · TP ${display(signal.take_profit, 6)} · R:R 1:${display(signal.rr, 2)}`
    : ["BUY", "SELL"].includes(signal.side) ? `WAIT — the last ${signal.side} signal expired. No active trade for the next candle.`
      : `WAIT — no approved ${chart.display_symbol || chart.symbol} ${chart.timeframe} entry. See the failed checks below.`;
  signalBox.append(plan);
  drawDetailCanvas(chart);
  const preview = chart.preview || { side: "WAIT", score: 0, reasons: ["Waiting for a live scan"] };
  byId("detail-preview").dataset.side = String(preview.side).toLowerCase();
  byId("detail-preview-side").textContent = preview.side;
  byId("detail-preview-score").textContent = `PROVISIONAL · ${preview.score ?? 0}/100 · updates every second`;
  byId("detail-preview-plan").textContent = ["BUY", "SELL"].includes(preview.side)
    ? `If this ${chart.display_symbol || chart.symbol} candle closes now, next ${chart.timeframe}: entry ${display(preview.entry, 6)} · SL ${display(preview.stop_loss, 6)} · TP ${display(preview.take_profit, 6)} · R:R 1:${display(preview.rr, 2)}`
    : `WAIT · ${preview.reasons?.join(" · ") || "No setup passed"}`;
  const stats = chart.stats || {}; const metrics = byId("detail-metrics"); metrics.replaceChildren();
  metrics.append(statCard("Signals", String(stats.signal_count || 0)),
    statCard("Completed win rate", stats.win_rate == null ? "—" : `${display(stats.win_rate, 1)}%`),
    statCard("Avg realized R", stats.avg_rr == null ? "—" : `${display(stats.avg_rr, 2)}R`),
    statCard("HTF confirmation", `${chart.higher_timeframe} ${chart.higher_trend || "RANGE"}`));
  const detailReasons = byId("detail-reasons"); detailReasons.replaceChildren();
  for (const reason of signal.reasons || []) { const item = document.createElement("li"); item.textContent = reason; detailReasons.append(item); }
  if (signal.factor_scores && Object.keys(signal.factor_scores).length) {
    const factors = document.createElement("b"); factors.textContent = "WEIGHTED FACTORS"; detailReasons.append(factors);
    for (const [name, value] of Object.entries(signal.factor_scores)) { const item = document.createElement("li"); item.textContent = `${name.replaceAll("_", " ")} · ${value}/15 max`; detailReasons.append(item); }
  }
  renderResults(chart.signal_log || []);
}

function drawDetailCanvas(chart) {
  drawCandles(byId("detail-canvas"), chart.candles || [], chart.forming || null,
    chart.indicators || {}, chart.structure || {}, chart.active_plan || null, chart.signal_log || [], drawingsFor(chart.id), chart.preview || null);
}

function renderResults(results) {
  const tbody = byId("result-rows"); tbody.replaceChildren();
  const completed = (results || []).filter(item => item.outcome && item.outcome !== "NO_TRADE").slice(-20).reverse();
  if (!completed.length) { tbody.append(emptyCell(document.createElement("tr"), 5, "Waiting for signals to reach TP, SL or expiry")); return; }
  for (const result of completed) {
    const row = document.createElement("tr");
    const time = document.createElement("td"); time.textContent = new Date(result.candle_ts).toLocaleString();
    const side = document.createElement("td"); side.textContent = result.side;
    const score = document.createElement("td"); score.textContent = `${result.score}%`;
    const rr = document.createElement("td"); rr.textContent = result.rr == null ? "—" : `1:${display(result.rr, 2)}`;
    const outcome = document.createElement("td"); outcome.textContent = result.outcome === "TP" ? `TP +${display(result.result_r, 2)}R` : result.outcome === "SL" ? "SL −1R" : `${result.outcome} ${display(result.result_r, 2)}R`;
    row.append(time, side, score, rr, outcome); tbody.append(row);
  }
}

function openDetail(id) { const chart = chartMap.get(id); if (!chart) return; selectedChartId = id; byId("backtest-result").textContent = "Backtest is not run yet."; backtestForChart = null; if (!detailDialog.open) detailDialog.showModal(); renderDetail(chart); }

function formatBacktest(result) {
  const percent = value => value == null ? "—" : `${display(value, 2)}%`;
  const factor = result.profit_factor == null ? "—" : String(result.profit_factor);
  return `Closed trades: ${result.trades} · Wins: ${result.wins}\nWin rate: ${percent(result.win_rate)} · Profit factor: ${factor}\nMax drawdown: ${percent(result.max_drawdown_pct)} · Net return: ${percent(result.total_return_pct)}\nEquity: ${display(result.starting_equity, 2)} → ${display(result.ending_equity, 2)}\nFees: ${result.fees_pct_per_side}%/side · Slippage: ${result.slippage_bps_per_side} bps/side · Risk: ${result.risk_pct}%/trade\nHistory: up to 500 closed bars · next-candle-open fills · stop-first on ambiguous bars`;
}

async function runBacktest() {
  const id = selectedChartId; if (!id) return;
  const button = byId("run-backtest"); button.disabled = true; byId("backtest-result").textContent = "Loading closed candles and running the shared rules…";
  try {
    const response = await fetch(`/api/charts/${encodeURIComponent(id)}/backtest`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fee_pct_per_side: Number(byId("fee-setting").value), slippage_bps_per_side: Number(byId("slippage-setting").value) }) });
    const result = await response.json(); if (!response.ok) throw new Error(result.error || "Backtest failed");
    backtestForChart = id; byId("backtest-result").textContent = formatBacktest(result);
  } catch (error) { byId("backtest-result").textContent = error.message; }
  finally { button.disabled = false; }
}

function playSignalSound() {
  try {
    audioContext ||= new AudioContext();
    const oscillator = audioContext.createOscillator(), gain = audioContext.createGain();
    oscillator.type = "sine"; oscillator.frequency.value = 780; gain.gain.setValueAtTime(0.08, audioContext.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, audioContext.currentTime + 0.35);
    oscillator.connect(gain); gain.connect(audioContext.destination); oscillator.start(); oscillator.stop(audioContext.currentTime + 0.36);
  } catch { /* Browser audio can be unavailable or blocked. */ }
}

function alertNewSignal(chart, previousSignal, nextSignal) {
  if (!nextSignal || !["BUY", "SELL"].includes(nextSignal.side) || previousSignal?.candle_ts === nextSignal.candle_ts) return;
  const message = `${chart.symbol} ${chart.timeframe}: ${nextSignal.side} for next candle · score ${nextSignal.score}%`;
  if (byId("sound-toggle").checked) playSignalSound();
  if (byId("notification-toggle").checked && "Notification" in window && Notification.permission === "granted") new Notification("Signal Desk", { body: message });
}

function onMessage(event) {
  let message; try { message = JSON.parse(event.data); } catch { return; }
  if (message.type === "snapshot") {
    chartMap.clear(); chartRoot.replaceChildren(); maxCharts = message.max_charts || maxCharts;
    for (const chart of message.charts || []) { chartMap.set(chart.id, chart); drawCard(chart); }
    renderSummary(); syncForm(); setConnection("live"); return;
  }
  if (message.type === "chart_added") { upsert(message.chart); return; }
  if (message.type === "chart_removed") {
    chartMap.delete(message.chart_id); chartRoot.querySelector(`[data-chart-id="${CSS.escape(message.chart_id)}"]`)?.remove();
    if (selectedChartId === message.chart_id) { selectedChartId = null; detailDialog.close(); }
    renderSummary(); syncForm(); return;
  }
  const chart = chartMap.get(message.chart_id); if (!chart) return;
  if (message.type === "candle_update") {
    chart.forming = message.candle; chart.price = message.candle.c; chart.connected = true; chart.fresh = true;
    chart.active_plan = message.active_plan; chart.signal_active = Boolean(message.signal_active);
  } else if (message.type === "candle_closed") {
    const previous = chart.signal;
    if (!chart.candles.some(item => item.t === message.candle.t)) { chart.candles.push(message.candle); chart.candles = chart.candles.slice(-500); }
    chart.forming = null; chart.price = message.candle.c; chart.connected = true;
    chart.trend = message.trend; chart.higher_trend = message.higher_trend;
    chart.indicators = message.indicators || chart.indicators; chart.structure = message.structure || chart.structure;
    chart.signal = message.signal; chart.active_plan = message.active_plan;
    chart.signal_active = Boolean(message.signal_active); chart.fresh = true;
    chart.signal_log = message.signal_log || chart.signal_log; chart.stats = message.stats || chart.stats;
    alertNewSignal(chart, previous, chart.signal);
  } else if (message.type === "higher_update") {
    chart.higher_trend = message.higher_trend;
  } else if (message.type === "preview_update") {
    chart.preview = message.preview;
  } else if (message.type === "chart_connection") {
    chart.connected = Boolean(message.connected); chart.fresh = Boolean(message.connected); if (!chart.connected) { chart.signal_active = false; chart.active_plan = null; } if (message.higher_connected === false) chart.higher_trend = "STALE";
  }
  upsert(chart);
}

function connect() {
  socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  socket.addEventListener("open", () => { retryMs = 500; setConnection("live"); });
  socket.addEventListener("message", onMessage);
  socket.addEventListener("close", () => { setConnection("reconnecting"); window.setTimeout(connect, retryMs); retryMs = Math.min(30_000, retryMs * 2); });
  socket.addEventListener("error", () => socket.close());
}

async function loadMarkets() {
  try {
    const response = await fetch("/api/markets"); allMarkets = await response.json(); renderMarketOptions();
  } catch { byId("form-note").textContent = "Symbol list unavailable; check the connection."; }
}

function renderMarketOptions() {
  const forex = byId("market-type").value === "forex", list = byId("market-list"), input = byId("symbol-input");
  const source = forex ? "BIQUOTE FX" : "BINANCE SPOT";
  const markets = allMarkets.filter(item => item.source === source);
  list.replaceChildren();
  for (const item of markets) {
    const option = document.createElement("option"); option.value = item.symbol;
    option.label = `${item.display_symbol || item.symbol} · ${item.base}${item.quote ? ` / ${item.quote}` : ""}`;
    list.append(option);
  }
  const supported = forex ? ["1m"] : ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w"];
  const timeframe = byId("timeframe-input"), prior = timeframe.value; timeframe.replaceChildren();
  for (const value of supported) { const option = document.createElement("option"); option.value = value; option.textContent = value; timeframe.append(option); }
  timeframe.value = supported.includes(prior) ? prior : forex ? "1m" : "5m";
  if (!markets.some(item => item.symbol === input.value)) {
    const preferred = forex ? "FX:EURUSD" : "BTC/USDT";
    input.value = markets.find(item => item.symbol === preferred)?.symbol || markets[0]?.symbol || "";
  }
  byId("form-note").textContent = markets.length
    ? forex
      ? `${markets.length} listed Forex pairs · 1m signals only (EMA200 warmup) · Biquote feed`
      : `${markets.length} listed Binance Spot crypto pairs · feed shown on each chart`
    : `The ${forex ? "Forex" : "crypto"} symbol list is unavailable.`;
}

byId("add-chart").addEventListener("submit", addChart);
byId("market-type").addEventListener("change", renderMarketOptions);
byId("symbol-input").addEventListener("input", event => { event.target.value = event.target.value.toUpperCase(); });
byId("detail-close").addEventListener("click", () => detailDialog.close());
detailDialog.addEventListener("click", event => { if (event.target === detailDialog) detailDialog.close(); });
byId("run-backtest").addEventListener("click", runBacktest);
for (const button of document.querySelectorAll("[data-tool]")) button.addEventListener("click", () => {
  activeTool = button.dataset.tool;
  for (const item of document.querySelectorAll("[data-tool]")) item.classList.toggle("is-selected", item === button);
  byId("drawing-help").textContent = ({
    pan: "Drag to pan · scroll to zoom", hline: "Click a price to add a horizontal level",
    trend: "Drag between two candle prices to draw a trend line", rectangle: "Drag to mark a price zone",
    fib: "Drag swing low to high (or high to low) for Fibonacci retracements",
    long: "Click entry, then stop price to draw manual long entry / SL / TP",
    short: "Click entry, then stop price to draw manual short entry / SL / TP",
  })[activeTool];
});
for (const button of document.querySelectorAll("[data-detail-zoom]")) button.addEventListener("click", () => {
  if (!selectedChartId) return;
  const canvas = byId("detail-canvas");
  if (button.dataset.detailZoom === "reset") resetCanvasView(canvas);
  else zoomCanvas(canvas, button.dataset.detailZoom === "in" ? .8 : 1.25);
  const chart = chartMap.get(selectedChartId); if (chart) drawDetailCanvas(chart);
});
byId("drawing-undo").addEventListener("click", () => {
  if (!selectedChartId) return;
  drawingStore[selectedChartId] = drawingsFor(selectedChartId).slice(0, -1); persistDrawings(); refreshChart(selectedChartId);
});
byId("drawing-clear").addEventListener("click", () => {
  if (!selectedChartId) return;
  drawingStore[selectedChartId] = []; persistDrawings(); refreshChart(selectedChartId);
});
byId("manual-level-form").addEventListener("submit", event => {
  event.preventDefault(); if (!selectedChartId) return;
  const side = byId("manual-side").value, entry = Number(byId("manual-entry").value);
  const stop = Number(byId("manual-stop").value), target = Number(byId("manual-target").value);
  const valid = [entry, stop, target].every(Number.isFinite) && (side === "BUY" ? stop < entry && target > entry : target < entry && entry < stop);
  if (!valid) { byId("manual-level-note").textContent = "BUY order: SL < entry < TP. SELL order: TP < entry < SL."; return; }
  appendDrawing(selectedChartId, { type: "position", side, entry, stop_loss: stop, take_profit: target, label: `MANUAL ${side}`, created_at: Date.now() });
  byId("manual-level-note").textContent = "Entry, SL and TP added to this chart and saved in this browser.";
});
bindCanvas(byId("detail-canvas"), "detail", true);
byId("notification-toggle").addEventListener("change", async event => {
  if (!event.target.checked || !("Notification" in window)) return;
  const permission = await Notification.requestPermission();
  if (permission !== "granted") { event.target.checked = false; byId("form-note").textContent = "Browser notifications were not enabled."; }
});
document.addEventListener("keydown", event => { if (event.key === "Escape" && detailDialog.open) detailDialog.close(); });
window.addEventListener("resize", () => { for (const chart of chartMap.values()) drawCard(chart); if (selectedChartId && detailDialog.open) renderDetail(chartMap.get(selectedChartId)); });
function updateClock() { byId("clock").textContent = new Intl.DateTimeFormat(undefined, { timeZoneName: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date()); }
updateClock(); window.setInterval(updateClock, 1000); syncForm(); loadMarkets(); connect();
