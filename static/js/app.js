/* Stock Buy/Sell Simulator - frontend logic (vanilla JS) */

const $ = (id) => document.getElementById(id);
const state = {
  authed: false,
  watchlist: [],
  selected: null,       // csv symbol
  selectedQuote: null,
  quotes: {},           // csv_symbol -> quote item
  pollTimer: null,
  searchTimer: null,
  es: null,             // EventSource for real-time stream
  product: "CNC",       // active order product: CNC | Intraday | MTF
  segment: "equity",    // active search segment: equity | futures | options
};

// Leverage per product (must match backend LEVERAGE).
const LEVERAGE = { CNC: 1, Intraday: 5, MTF: 4 };
const PRODUCT_HINT = {
  CNC: "CNC · carry-forward, no leverage. Pay the full order value.",
  Intraday: "Intraday · 5X leverage. Only 1/5 of order value blocked as margin. Square off same day.",
  MTF: "MTF · 4X leverage. Only 1/4 blocked; 0.04%/day charged on the funded (borrowed) amount.",
};

const fmt = (n, d = 2) =>
  (n === null || n === undefined || isNaN(n)) ? "—" :
  Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });

const fmtInt = (n) =>
  (n === null || n === undefined || isNaN(n)) ? "—" :
  Number(n).toLocaleString("en-IN");

// ---------------------------------------------------------------- status / auth
async function loadStatus() {
  try {
    const r = await fetch("/api/status");
    const d = await r.json();
    state.authed = d.authenticated;
    $("login-btn").classList.toggle("hidden", state.authed);
    $("logout-btn").classList.toggle("hidden", !state.authed);
    $("auth-banner").classList.toggle("hidden", state.authed);
    if (d.profile && d.profile.name) {
      $("user-name").textContent = "👤 " + d.profile.name;
    }
  } catch (e) { console.error(e); }
}

$("login-btn").addEventListener("click", () => { window.location.href = "/login"; });
$("logout-btn").addEventListener("click", async () => {
  await fetch("/api/logout", { method: "POST" });
  window.location.reload();
});

// ---------------------------------------------------------------- search
$("search-input").addEventListener("input", (e) => {
  clearTimeout(state.searchTimer);
  const q = e.target.value.trim();
  if (!q) { $("search-results").classList.add("hidden"); return; }
  state.searchTimer = setTimeout(() => doSearch(q), 200);
});

$("segment-select").addEventListener("change", (e) => {
  state.segment = e.target.value;
  const q = $("search-input").value.trim();
  $("search-results").classList.add("hidden");
  if (q) doSearch(q);
});

async function doSearch(q) {
  const r = await fetch("/api/search?q=" + encodeURIComponent(q)
                        + "&segment=" + state.segment);
  const d = await r.json();
  const box = $("search-results");
  box.innerHTML = "";
  const results = d.results || [];
  if (!results.length) {
    box.innerHTML = `<div class="res-hint">${d.loading ? "Loading symbol list…"
                                                        : "No matches"}</div>`;
    box.classList.remove("hidden");
    return;
  }
  results.forEach((sym) => {
    const div = document.createElement("div");
    div.className = "res-item";
    const inList = state.watchlist.includes(sym);
    div.innerHTML = `<span class="res-sym" title="${sym}">${sym}${symBadge(sym)}</span>
                     <span class="add-tag" title="Add to watchlist">${inList ? "✓" : "+"}</span>`;
    div.addEventListener("click", () => {
      if (!inList) addToWatchlist(sym);
      $("search-input").value = "";
      box.classList.add("hidden");
    });
    box.appendChild(div);
  });
  box.classList.remove("hidden");
}

document.addEventListener("click", (e) => {
  if (!e.target.closest(".search-wrap")) $("search-results").classList.add("hidden");
});

function isIndex(sym) {
  return ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"].includes(sym);
}

// Segment/contract badge for a symbol (index / FUT / OPT). F&O symbols carry
// the full "NSE:" prefix; equity shorts get no badge.
function symBadge(sym) {
  if (isIndex(sym)) return ' <span class="idx-badge">IDX</span>';
  if (sym.startsWith("NSE:")) {
    if (sym.endsWith("FUT")) return ' <span class="seg-badge fut">FUT</span>';
    if (sym.endsWith("CE") || sym.endsWith("PE")) return ' <span class="seg-badge opt">OPT</span>';
  }
  return "";
}

// ---------------------------------------------------------------- watchlist
async function loadWatchlist() {
  const r = await fetch("/api/watchlist");
  const d = await r.json();
  state.watchlist = d.watchlist || [];
  renderWatchlist();
  if (state.watchlist.length) pollQuotes();
}

async function addToWatchlist(sym) {
  const r = await fetch("/api/watchlist", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ symbol: sym }),
  });
  const d = await r.json();
  if (d.ok) {
    state.watchlist = d.watchlist;
    renderWatchlist();
    pollQuotes();
  } else { alert(d.message || "Could not add"); }
}

async function removeFromWatchlist(sym) {
  const r = await fetch("/api/watchlist", {
    method: "DELETE", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ symbol: sym }),
  });
  const d = await r.json();
  state.watchlist = d.watchlist;
  if (state.selected === sym) { state.selected = null; renderDetail(); }
  renderWatchlist();
  pollQuotes();
}

function renderWatchlist() {
  const ul = $("watchlist");
  ul.innerHTML = "";
  $("watchlist-empty").classList.toggle("hidden", state.watchlist.length > 0);
  state.watchlist.forEach((sym) => {
    const q = state.quotes[sym];
    const li = document.createElement("li");
    if (sym === state.selected) li.classList.add("active");
    const price = q ? fmt(q.lp) : "—";
    const chg = q ? `${q.chp >= 0 ? "+" : ""}${fmt(q.chp, 2)}%` : "";
    const chgCls = q ? (q.chp >= 0 ? "pos" : "neg") : "";
    li.innerHTML = `
      <span class="wl-sym" title="${sym}">${sym}${symBadge(sym)}</span>
      <span class="wl-price">${price}</span>
      <span class="wl-chg ${chgCls}">${chg}</span>
      <span class="wl-remove" title="Remove">×</span>`;
    li.addEventListener("click", (e) => {
      if (e.target.classList.contains("wl-remove")) {
        removeFromWatchlist(sym); return;
      }
      selectSymbol(sym);
    });
    ul.appendChild(li);
  });
}

// quote polling (fallback / initial snapshot)
async function pollQuotes() {
  if (!state.watchlist.length || !state.authed) return;
  try {
    const r = await fetch("/api/quotes?symbols=" + state.watchlist.join(","));
    const d = await r.json();
    if (d.s === "ok" && d.d) {
      d.d.forEach((item) => {
        const sym = item.csv_symbol || (item.n || "").replace("NSE:", "").replace("-EQ", "");
        state.quotes[sym] = { ...(state.quotes[sym] || {}), ...item };
      });
      renderWatchlist();
      if (state.selected && state.quotes[state.selected]) {
        updateDetailFromQuote(state.quotes[state.selected]);
      }
    }
  } catch (e) { console.error(e); }
}

function startPolling() {
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(pollQuotes, 5000);
}

function stopPolling() { clearInterval(state.pollTimer); state.pollTimer = null; }

// ---------------------------------------------------------------- real-time SSE stream
function setLive(stateName) {
  const dot = $("live-dot");
  dot.className = "live-dot " + stateName;
  dot.title = { on: "Real-time stream live", off: "Connecting…", err: "Stream offline (using polling)" }[stateName];
}

function startStream() {
  if (!state.authed || state.es) return;
  try {
    const es = new EventSource("/api/stream");
    state.es = es;
    es.onopen = () => { setLive("on"); stopPolling(); };
    es.onmessage = (ev) => {
      let t;
      try { t = JSON.parse(ev.data); } catch { return; }
      if (!t || !t.csv_symbol) return;
      const sym = t.csv_symbol;
      // merge tick into existing quote (keep description from snapshot)
      const prev = state.quotes[sym] || {};
      state.quotes[sym] = { ...prev, ...t };
      renderWatchlist();
      if (state.selected === sym) updateDetailFromQuote(state.quotes[sym]);
      // update holdings LTP in-place for snappy P&L
      if (t.lp) refreshHoldingPnl(sym, t.lp);
    };
    es.onerror = () => {
      setLive("err");
      es.close();
      state.es = null;
      // fall back to polling until the stream reconnects (next focus/refresh)
      if (!state.pollTimer) startPolling();
      setTimeout(startStream, 5000);
    };
  } catch (e) {
    setLive("err");
    if (!state.pollTimer) startPolling();
  }
}

// ---------------------------------------------------------------- selection / detail
function selectSymbol(sym) {
  state.selected = sym;
  renderWatchlist();
  renderDetail();
  loadDepth(sym);
}

function renderDetail() {
  if (!state.selected) {
    $("no-selection").classList.remove("hidden");
    $("stock-detail").classList.add("hidden");
    return;
  }
  $("no-selection").classList.add("hidden");
  $("stock-detail").classList.remove("hidden");
  $("sel-symbol").textContent = state.selected + (isIndex(state.selected) ? " (Index)" : "");
  $("sel-desc").textContent = "";
  if (state.quotes[state.selected]) updateDetailFromQuote(state.quotes[state.selected]);
}

function updateDetailFromQuote(q) {
  state.selectedQuote = q;
  $("sel-ltp").textContent = fmt(q.lp);
  const chg = q.ch || 0;
  const chp = q.chp || 0;
  const cls = chp >= 0 ? "pos" : "neg";
  $("sel-change").className = "change " + cls;
  $("sel-change").textContent = `${chg >= 0 ? "+" : ""}${fmt(chg)} (${chp >= 0 ? "+" : ""}${fmt(chp, 2)}%)`;
  $("sel-open").textContent = fmt(q.open_price);
  $("sel-high").textContent = fmt(q.high_price);
  $("sel-low").textContent = fmt(q.low_price);
  $("sel-pc").textContent = fmt(q.prev_close_price);
  $("sel-vol").textContent = fmtInt(q.volume);
  $("sel-ba").textContent = `${fmt(q.bid)} / ${fmt(q.ask)}`;
  $("sel-desc").textContent = q.description || "";
  // pre-fill price input with LTP if user hasn't typed
  if (!$("price-input").dataset.touched) $("price-input").value = q.lp;
  updateOrderValue();
}

async function loadDepth(sym) {
  if (!state.authed || isIndex(sym)) return;
  try {
    const r = await fetch("/api/depth?symbol=" + encodeURIComponent(sym));
    const d = await r.json();
    // depth response: {d: {SYMBOL: {totalbuyqty, bids, ask, v, ...}}}
    if (d.s === "ok" && d.d) {
      const dd = Object.values(d.d)[0];
      if (dd) $("sel-vol").textContent = fmtInt(dd.v);
    }
  } catch (e) { console.error(e); }
}

// ---------------------------------------------------------------- trade panel
$("price-input").addEventListener("input", () => {
  $("price-input").dataset.touched = "1";
  updateOrderValue();
});
$("qty-input").addEventListener("input", updateOrderValue);

// Product selector (CNC / Intraday / MTF)
document.querySelectorAll("#product-group .prod-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.product = btn.dataset.product;
    document.querySelectorAll("#product-group .prod-btn")
      .forEach((b) => b.classList.toggle("active", b === btn));
    $("product-hint").textContent = PRODUCT_HINT[state.product] || "";
    updateOrderValue();
  });
});

function updateOrderValue() {
  const qty = parseFloat($("qty-input").value) || 0;
  const price = parseFloat($("price-input").value) ||
                (state.selectedQuote ? state.selectedQuote.lp : 0);
  const value = qty * price;
  const lev = LEVERAGE[state.product] || 1;
  $("order-value").textContent = "₹ " + fmt(value);
  $("margin-needed").textContent = "₹ " + fmt(value / lev) +
    (lev > 1 ? `  (${lev}X)` : "");
}

async function placeTrade(action, opts = {}) {
  const product = opts.product || state.product;
  const qty = opts.qty != null ? opts.qty : (parseInt($("qty-input").value, 10) || 0);
  if (!state.selected && !opts.symbol) return;
  const symbol = opts.symbol || state.selected;
  if (isIndex(symbol)) {
    showTradeMsg("Cannot place orders on an index.", true); return;
  }
  if (!state.authed) { showTradeMsg("Login to Fyers first.", true); return; }
  if (!qty || qty <= 0) { showTradeMsg("Enter a valid quantity.", true); return; }
  const price = opts.price != null ? opts.price :
                (parseFloat($("price-input").value) || null);
  const r = await fetch("/api/trade", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ symbol, action, qty, product, price }),
  });
  const d = await r.json();
  if (d.ok) {
    const execPrice = price || (state.selectedQuote ? state.selectedQuote.lp : 0);
    showTradeMsg(`${action.toUpperCase()} ${qty} ${symbol} (${product}) @ ₹${fmt(execPrice)}`, false);
    loadPortfolio();
  } else {
    showTradeMsg(d.message || "Trade failed", true);
  }
}

function showTradeMsg(msg, isErr) {
  const el = $("trade-msg");
  el.textContent = msg;
  el.className = "trade-msg " + (isErr ? "err" : "ok");
  setTimeout(() => { el.textContent = ""; el.className = "trade-msg"; }, 4000);
}

$("buy-btn").addEventListener("click", () => placeTrade("buy"));
$("sell-btn").addEventListener("click", () => placeTrade("sell"));

// ---------------------------------------------------------------- portfolio
async function loadPortfolio() {
  const r = await fetch("/api/portfolio");
  const p = await r.json();
  $("cash").textContent = "₹ " + fmt(p.cash);

  let invested = 0, pnl = 0;
  const body = $("holdings-body");
  body.innerHTML = "";
  const entries = Object.entries(p.holdings || {});
  $("holdings-empty").classList.toggle("hidden", entries.length > 0);
  entries.forEach(([key, h]) => {
    const product = h.product || "CNC";
    const ltp = h.ltp || h.avg_price;
    const hpnl = (ltp - h.avg_price) * h.qty;
    // Invested = the user's own money currently locked (margin).
    invested += h.margin || (h.avg_price * h.qty);
    pnl += hpnl;
    const tr = document.createElement("tr");
    tr.dataset.key = key;
    tr.innerHTML = `
      <td>${h.symbol}</td>
      <td><span class="prod-badge ${product}">${product}</span></td>
      <td>${h.qty}</td>
      <td>${fmt(h.avg_price)}</td>
      <td class="h-ltp">${fmt(ltp)}</td>
      <td class="${hpnl >= 0 ? "pos" : "neg"} h-pnl">${hpnl >= 0 ? "+" : ""}${fmt(hpnl)}</td>
      <td><button class="close-btn" title="Close ${product} position at LTP">×</button></td>`;
    tr.addEventListener("click", () => selectSymbol(h.symbol));
    tr.querySelector(".close-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      closePosition(h.symbol, product, h.qty);
    });
    tr.style.cursor = "pointer";
    body.appendChild(tr);
  });
  $("invested").textContent = "₹ " + fmt(invested);
  const pnlEl = $("pnl");
  pnlEl.textContent = (pnl >= 0 ? "+₹ " : "-₹ ") + fmt(Math.abs(pnl));
  pnlEl.className = "value " + (pnl >= 0 ? "pos" : "neg");

  // trade history
  const hist = $("trade-history");
  hist.innerHTML = "";
  [...(p.trades || [])].reverse().slice(0, 50).forEach((t) => {
    const row = document.createElement("div");
    row.className = "th-row";
    const time = new Date(t.time * 1000).toLocaleString("en-IN");
    if (t.action === "interest") {
      row.innerHTML = `
        <span><span class="tag interest">INT</span> ${t.symbol} MTF funding −₹${fmt(t.notional)}</span>
        <span class="muted">${time}</span>`;
    } else {
      row.innerHTML = `
        <span><span class="tag ${t.action}">${t.action.toUpperCase()}</span> ${t.symbol} ×${t.qty} @ ${fmt(t.price)}</span>
        <span class="muted">${time}</span>`;
    }
    hist.appendChild(row);
  });
}

// Close an entire open position at the live LTP (sells full qty).
async function closePosition(symbol, product, qty) {
  if (!confirm(`Close ${qty} ${symbol} (${product}) at market (LTP)?`)) return;
  const r = await fetch("/api/trade", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ symbol, action: "sell", qty, product }),
  });
  const d = await r.json();
  if (d.ok) {
    showTradeMsg(`Closed ${qty} ${symbol} (${product}) at LTP`, false);
    loadPortfolio();
  } else {
    showTradeMsg(d.message || "Close failed", true);
  }
}

$("refresh-btn").addEventListener("click", loadPortfolio);
$("reset-btn")?.addEventListener("click", async () => {
  if (confirm("Reset portfolio to ₹10,00,000 cash and clear all holdings?")) {
    await fetch("/api/reset", { method: "POST" });
    loadPortfolio();
  }
});

// Add virtual funds
$("add-funds-btn").addEventListener("click", async () => {
  const input = prompt("Add virtual cash (₹):", "100000");
  if (input === null) return;
  const amount = parseFloat(input);
  if (!amount || amount <= 0) { alert("Enter a positive amount."); return; }
  const r = await fetch("/api/funds", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ amount }),
  });
  const d = await r.json();
  if (d.ok) loadPortfolio();
  else alert(d.message || "Could not add funds");
});

// Live P&L refresh for holdings on each tick (without full reload)
function refreshHoldingPnl(csvSym, ltp) {
  const rows = document.querySelectorAll("#holdings-body tr");
  rows.forEach((tr) => {
    // key = "fyers_symbol::product"; csv symbol is the first td text
    if (tr.children[0].textContent !== csvSym) return;
    const avg = parseFloat(tr.children[3].textContent.replace(/,/g, "")) || 0;
    const qty = parseInt(tr.children[2].textContent, 10) || 0;
    const pnl = (ltp - avg) * qty;
    const ltpCell = tr.querySelector(".h-ltp");
    const pnlCell = tr.querySelector(".h-pnl");
    if (ltpCell) ltpCell.textContent = fmt(ltp);
    if (pnlCell) {
      pnlCell.textContent = (pnl >= 0 ? "+" : "") + fmt(pnl);
      pnlCell.className = "h-pnl " + (pnl >= 0 ? "pos" : "neg");
    }
  });
}

// ---------------------------------------------------------------- init
(async function init() {
  $("product-hint").textContent = PRODUCT_HINT[state.product] || "";
  await loadStatus();
  await loadWatchlist();
  await loadPortfolio();
  await pollQuotes();          // initial snapshot (works even when market closed)
  startStream();               // real-time ticks (when market open)
  if (!state.es) startPolling(); // fallback if SSE didn't start
  // if returned from Fyers login, refresh status + start streaming
  if (new URLSearchParams(location.search).get("auth") === "success") {
    setTimeout(() => { loadStatus().then(() => { pollQuotes(); startStream(); }); }, 1500);
  }
})();