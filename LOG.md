# LOG — Stock Buy/Sell Simulator

> Maintained so the next login / session can quickly understand the code
> structure and continue work. Update this file whenever you change something
> significant.

## Last updated
2026-06-30 — **Live symbol universe from Fyers + F&O in the watchlist with a
segment dropdown.** See "Feature 2026-06-30" below. (Earlier today: WebSocket
reconnect-on-token-refresh fix — see "Fix 2026-06-30".)

## Feature 2026-06-30 (live NSE_CM/NSE_FO symbol lists + F&O watchlist)
The searchable universe was the static offline `NSE_FO_stock.csv` (216
hand-picked symbols, equities + a few indices). It now comes from Fyers'
official instrument files, and **Futures & Options** contracts can be added to
the watchlist.

**New module `symindex.py`** (`SymbolIndex` singleton, `index`):
- Downloads `https://public.fyers.in/sym_details/NSE_CM.csv` (Capital Market)
  with a **30-day TTL** and `…/NSE_FO.csv` (Equity Derivatives) with a **1-day
  TTL** into a gitignored `sym_cache/`. `requests` (already a dep). Temp
  download file is PID-unique so the debug reloader's parent+child can't
  clobber each other.
- Both CSVs are header-less and multi-column. The Fyers symbol column is
  located by **scanning for the `NSE:`-prefixed cell** (robust to column
  shifts — its actual index is 9 in both files, not what a naive reader might
  guess), and the F&O expiry is the unique 10-digit-epoch cell.
- Parses into three lists: `equities` (short `SBIN`, from `*-EQ` rows +
  the 5 hardcoded indices), `futures` (full `NSE:…FUT`), `options`
  (full `NSE:…CE/PE`). **Expired F&O contracts (`expiry < now`) are dropped**
  — the reason for the daily refresh, since Fyers rejects queries on expired
  symbols.
- Refresh runs in a **background daemon thread**; startup/search never block.
  Stale cache is served while a refresh is in flight. `maybe_refresh_async()`
  checks file mtimes first, so calling it on every search is cheap and only
  spawns a thread when a TTL has actually elapsed (self-heals a long-running
  app past the daily FO boundary without a restart).

**`symbols.py`:** `to_fyers_symbol` / `fyers_to_csv` now pass a full `NSE:`
symbol (F&O contract) through unchanged; equities/indices keep the
short↔`NSE:…-EQ`/`-INDEX` conversion. `is_index` unchanged (short names only),
so F&O symbols — including index FUTs — are tradable in the simulator.

**`app.py`:** `NSE_SYMBOLS` (offline) is kept only as the instant startup seed
for `sym_index.equities` (so equity search/validation work before the first CM
download finishes). `/api/search` takes a `segment` param (`equity` | `futures`
| `options`) and returns `{results, segment, loading, count}`. Watchlist POST
and trade validation now use `sym_index.all_symbols()` (equities + futures +
options). Startup kicks `sym_index.maybe_refresh_async()` and prints the
equity count (F&O populates in the background a few seconds later).

**Frontend** (`templates/index.html`, `static/js/app.js`, `static/css/style.css`):
a `<select id="segment-select">` (Equity / Futures / Options) above the search
input. Search sends `&segment=`; results show the raw symbol (equity short, F&O
full `NSE:…`) with an `IDX`/`FUT`/`OPT` badge. The watchlist row shows the raw
symbol (long F&O symbols wrap within the `1fr` column via `overflow-wrap:
anywhere`). Cache-bust bumped `?v=3` → `?v=4`.

**Known limitation:** F&O trading in the simulator uses a simple share `qty`
(no lot-size modeling). A real F&O order is in lots; the simulator treats 1
"share" = 1 contract-unit at LTP. Fine for a simulator; flagged here if lot
sizes are ever wanted.

`NSE_FO_stock.csv` stays in-repo as the startup seed/fallback but is no longer
the primary source once `sym_cache/NSE_CM.csv` is downloaded.

## Fix 2026-06-30 (live-stream socket dies after token expiry)
**Symptom:** `/api/stream` returned only the `hello` event, no ticks, even
after re-logging in. `fyersDataSocket.log` ended with `Token is expired` /
`WinError 10054` and then went silent.

**Root cause:** `FyersDataSocket` is created with `reconnect=True`. When the
access token expires, the SDK auto-reconnects up to 50 times using the SAME
stale token (all fail with code -99 "Token is expired"), then gives up — and
the user `on_close` callback is **never** invoked in that path (it only fires
when `restart_flag` is False). So `StreamManager.started` stayed True forever.
On re-login, `stream.start(new_token)` saw `started=True` and took the
`_apply_subscriptions()` branch on the dead socket; the new token was stored in
`self.token` but never passed to a new `FyersDataSocket`.

**Fix (`stream.py`):** `StreamManager.start()` now detects a token change (or no
live socket) and, in a daemon thread, calls `close_connection()` on the old
socket (sets `restart_flag=False`, joins threads), re-instantiates
`FyersDataSocket` with the new token (re-runs `__init__` on the singleton, so
`__access_token` is refreshed) and `connect()`s. A `self.connecting` guard
prevents double-reconnect. Same-token + live-socket calls still just refresh
subscriptions. Running teardown/connect in a daemon thread means the blocking
SDK calls never stall a Flask request handler. Verified live: ticks for TCS,
GODREJCP, ADANIENSOL, FINNIFTY flowing with changing LTPs after the fix.

**Recovery note:** a plain `app.py` restart also clears a dead socket (fresh
process → `started=False` → `start(token)` connects with the current valid
token). The patch makes re-login-without-restart work too.

## Upgrade 2026-06-29 (products + leverage + close + watchlist fix)
**Watchlist row height bug:** `li` had a 3-column grid but the JS rendered
4 spans (symbol, price, chg, remove-×), so the × wrapped to a second line.
Fix: grid `1fr auto auto 18px` (4 cols) + smaller font (13px)/padding (5px)
so more scripts fit. (`static/css/style.css`)

**Order products (Intraday 5X / CNC / MTF 4X):**
- New constants in `app.py`: `PRODUCT_CANON`, `LEVERAGE={"CNC":1,
  "Intraday":5,"MTF":4}`, `MTF_DAILY_RATE=0.0004`.
- Holdings are now keyed `"fyers_symbol::product"` (was bare fyers_symbol),
  each holding stores `product, qty, avg_price, margin` (your cash locked),
  `funded` (borrowed), and (MTF) `last_interest`.
- Buy: only `notional/leverage` (margin) is deducted from cash; the rest is
  `funded`. Sell: repays the proportional `funded` slice from proceeds; the
  remainder returns to cash. CNC = full notional, no borrow.
- MTF interest: `accrue_interest()` charges 0.04%/day on outstanding
  `funded`, deducts from cash, logs an `action:"interest"` trade. Called in
  `/api/portfolio` and `/api/trade`.
- `migrate_portfolio()` upgrades old bare-key holdings to `::CNC` with
  `margin=avg*qty, funded=0` (runs on load).
- Intraday "square off same day" is **not** auto-enforced — the user must
  close it (leverage is still granted). Could add auto square-off later.

**Per-position close:** Holdings table gained Product + Close(×) columns.
The × sells the full qty at live LTP (`closePosition` → `/api/trade`
sell). `refreshHoldingPnl` now matches rows by symbol + 7-column layout
(Symbol/Prod/Qty/Avg/LTP/P&L/Close).

**Frontend:** product selector buttons in the trade panel (CNC/Intraday·5X/
MTF·4X), live "Margin Needed" = orderValue/leverage, product hint line.
`placeTrade(action, opts)` sends `product`. Cache-bust bumped to `?v=3`.

**Verified offline** via Flask test client (prices supplied, no Fyers calls):
CNC/Intraday/MTF buys block correct margins; insufficient-margin rejected;
5X leverage lets you buy 5× your cash; MTF close realizes profit; 2-day
MTF interest = funded·0.0004·2; partial sell scales margin/funded/qty
proportionally. All passed.

NOTE: those tests wrote to the real `portfolio.json`; it was reset to the
clean ₹10,00,000 default afterward.

## Upgrade 2026-06-28 (streaming + funds)

## Upgrade 2026-06-28 (streaming + funds)
**Real-time data:** replaced 5s polling with true tick streaming.
- New `stream.py` — `StreamManager` wraps `fyers_apiv3.FyersWebsocket.data_ws`
  (FyersDataSocket). Connects once per process in a background thread,
  subscribes to the watchlist, and broadcasts normalized ticks to SSE clients.
- New `symbols.py` — shared `to_fyers_symbol` / `fyers_to_csv` / `is_index`
  + INDEX_MAP (imported by both `app.py` and `stream.py` to avoid circular
  imports). `app.py`'s local copies were removed in favour of this module.
- New route `GET /api/stream` — Server-Sent Events endpoint. Each browser tab
  gets a `queue.Queue`; the generator yields `data: {tick}\n\n` plus
  `: heartbeat` comments every 15s. Sends an initial `event: hello`.
- Watchlist add/remove calls `stream.set_symbols(wl)` → diffs and
  subscribe/unsubscribe. `maybe_start_stream()` is called from `/api/status`,
  `/api/stream`, and `/auth`.
- **Tick normalization:** SDK tick keys differ from the quotes API
  (`vol_traded_today`→`volume`, `bid_price`→`bid`, `ask_price`→`ask`).
  `_on_message` maps them to the same shape the frontend already consumes
  (`lp`, `chp`, `ch`, `open_price`, `high_price`, `low_price`,
  `prev_close_price`, `volume`, `bid`, `ask`).
- Frontend `static/js/app.js`: `EventSource('/api/stream')` updates
  `state.quotes` per tick, re-renders watchlist + selected detail, and
  refreshes holding P&L in place. A green pulsing **live-dot** in the top bar
  shows stream state (`on`/`off`/`err`). If SSE fails, it falls back to 5s
  polling and retries the stream every 5s. An initial `/api/quotes` snapshot
  is still fetched on load so prices show even when the market is closed.
- **Verified live:** socket connected, received a real tick
  `NSE:SBIN-EQ 1045.4`; `/api/stream` returns `event: hello` + heartbeats.

**Virtual cash:** the simulator already starts with ₹10,00,000
(`STARTING_CAPITAL`). Made it clearer and top-up-able:
- Top-bar pill relabeled **Virtual Cash**.
- New route `POST /api/funds` `{amount}` → adds to `portfolio.cash`.
- New **+ Funds** button (prompts for an amount, default ₹1,00,000).

**Files added/changed this round:** `symbols.py` (new), `stream.py` (new),
`app.py` (imports symbols+stream; `maybe_start_stream`; `/api/stream`;
`/api/funds`; watchlist→stream wiring), `templates/index.html` (live-dot,
+ Funds button, `?v=2` cache-bust on css/js), `static/css/style.css`
(live-dot styles), `static/js/app.js` (SSE + Add Funds + live P&L).

**Restart note:** the Flask debug auto-reloader can crash if a `.py` file is
mid-edit and temporarily invalid. If `http://127.0.0.1:5000` stops
responding, just run `venv/Scripts/python.exe app.py` again. After a code
change, do a **hard refresh** (Ctrl+F5) in the browser — the `?v=2` query
strings on css/js now force a cache miss on normal refresh too.

## Bugfix 2026-06-28 — "getting problem while authenticating"
**Symptom:** User logged in to Fyers successfully, token was saved to
`fyers_session.json`, but the UI stayed "not connected" and no prices/trades
worked.

**Root causes (both in `app.py` / `app.js`):**
1. `FyersModel` in fyers-apiv3 3.1.13 does **not** accept `token_path`. The
   constructor signature is `(is_async, log_path, client_id, token, log_level)`.
   `get_fyers()` passed `token_path=str(BASE_DIR)` → `TypeError` on **every**
   call, so `/api/status`, `/api/quotes`, `/api/trade`, `/api/portfolio` all
   returned 500. **Fix:** removed `token_path` from `get_fyers()`.
2. Fyers wraps quote fields under a `v` key: each quotes item is
   `{"n": "NSE:SBIN-EQ", "v": {"lp":..., "chp":..., "volume":...}, "s":"ok"}`.
   The code read `item["lp"]` etc. (→ None), so trades failed with
   "no LTP available" and the watchlist showed no prices. Depth is shaped
   differently: `{"d": {"NSE:SBIN-EQ": {...fields...}}}` (dict keyed by
   symbol, not a list). **Fix:** added `flatten_quote()` helper that merges
   `v` to the top level; used it in `/api/quotes`, `/api/trade`, and
   `/api/portfolio`. Frontend `loadDepth` now uses `Object.values(d.d)[0]`.
3. Frontend read `q.v` for volume, but after flattening the volume key is
   `volume` (and in depth it is `v`). **Fix:** `updateDetailFromQuote` uses
   `q.volume`; depth uses `dd.v`.

**Verified live after fix:** `get_profile` → name resolved; quotes →
`lp/chp/volume/csv_symbol/is_index` at top level; buy 5 SBIN at live LTP
₹1045.4 with no price supplied → executed, cash deducted, holding + P&L
shown. Test data then cleaned up (watchlist back to TCS, portfolio reset).

**Token note:** the saved access token (JWT) has `appType:100`, expires at
6:00 AM IST the next day (Fyers standard). It persists in
`fyers_session.json` and is reused across restarts; logout clears it.

## What this project is
A local web app that fetches **real-time market data from the Fyers API v3**
and lets the user **simulate** buy/sell trades (no real orders are placed).
Frontend = HTML/CSS/vanilla JS. Backend = Python/Flask.

## Tech & versions
- Python 3.14.5, virtual env at `./venv` (Windows: `venv/Scripts/python.exe`)
- Flask 3.1.3, fyers-apiv3 3.1.13, requests 2.31.0
- See `requirements.txt` (and the full transitive set installed in the venv).

## File map
```
stock buy sell simulator glm/
├── env.config            # Fyers credentials: app_id, secret_id, redirect_url (gitignore!)
├── NSE_FO_stock.csv      # Master list of NSE symbols (one per line)
├── app.py                # Flask backend: auth, market data, watchlist, simulated trades
├── requirements.txt      # pip dependencies
├── venv/                 # Python virtual environment (do not commit)
├── templates/
│   └── index.html        # Single-page UI (3-pane layout)
├── static/
│   ├── css/style.css     # Dark theme styling
│   └── js/app.js         # All frontend logic (search, watchlist, trade, portfolio)
├── fyers_session.json    # Persisted access token (auto-created, gitignored)
├── watchlist.json        # Persisted watchlist (auto-created, gitignored)
├── portfolio.json        # Persisted simulated portfolio (auto-created, gitignored)
├── LOG.md                # THIS FILE — code-structure log
├── README.md             # User-facing setup/usage instructions
└── .gitignore
```

## Architecture
- **One Flask app** (`app.py`) serves both the page (`/`) and a JSON API
  (`/api/...`). No CORS needed — same origin.
- **Auth (OAuth2 auth-code flow, Fyers v3):**
  1. `GET /login` → `SessionModel.generate_authcode()` → redirect browser to
     Fyers login page.
  2. Fyers redirects to `redirect_url` (`http://127.0.0.1:5000/auth`) with
     `?auth_code=...&state=...`
  3. `GET /auth` → `SessionModel.set_token(auth_code)` + `generate_token()`
     → save `access_token` to `fyers_session.json` → redirect to `/?auth=success`.
  4. Token persists across restarts (valid for the trading day). Logout clears
     the file.
- **Fyers client** built on demand via `get_fyers()` using the saved token.
- **Symbol mapping** (`to_fyers_symbol`): CSV symbol → `NSE:SYMBOL-EQ`.
  Indices (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50) map to
  `NSE:...-INDEX` and are watch-only (cannot be traded).

## API endpoints
| Method | Path | Purpose |
|--------|------|---------|
| GET    | `/` | Serve the SPA |
| GET    | `/login` | Redirect to Fyers login |
| GET    | `/auth` | OAuth callback, exchange code for token |
| GET    | `/api/status` | Auth status + profile |
| POST   | `/api/logout` | Clear saved token |
| GET    | `/api/search?q=` | Filter NSE_FO_stock.csv |
| GET    | `/api/quotes?symbols=A,B,C` | Live quotes (CSV symbols) |
| GET    | `/api/depth?symbol=A` | Market depth + OHLCV |
| GET    | `/api/account` | Profile + funds |
| GET    | `/api/stream` | **SSE** real-time tick stream (text/event-stream) |
| GET/POST/DELETE | `/api/watchlist` | Manage watchlist (body `{symbol}`) |
| GET    | `/api/portfolio` | Holdings enriched with live LTP + P&L |
| POST   | `/api/trade` | Simulated buy/sell `{symbol,action,qty,price?}` |
| POST   | `/api/funds` | Add virtual cash `{amount}` |
| POST   | `/api/reset` | Reset portfolio to ₹10,00,000 cash |

## Simulated trading rules (in `app.py` /trade)
- Starting cash: ₹10,00,000 (`STARTING_CAPITAL`).
- Buy: needs enough cash; averages the holding's avg price.
- Sell: needs enough holdings; adds cash; removes holding when qty hits 0.
- Index symbols cannot be traded.
- If `price` omitted in the request, the live LTP is fetched from Fyers.
- All trades are appended to `portfolio.trades` and shown in Trade History.

## Frontend behavior (`static/js/app.js`)
- On load: `/api/status` → `/api/watchlist` → `/api/portfolio` → start polling.
- Search box: debounced 200ms → `/api/search` dropdown; click `+` adds to
  watchlist.
- Watchlist prices refresh every 5s via `/api/quotes` (polling; no websocket).
- Clicking a watchlist row loads the center detail + `/api/depth`.
- Trade panel pre-fills price with LTP (user can override); BUY/SELL hit
  `/api/trade`; portfolio + cash/P&L pills refresh.
- Indices show an `IDX` badge and the trade buttons are disabled for them.

## How to run
```
venv/Scripts/python.exe app.py
# open http://127.0.0.1:5000  →  click "Login to Fyers"
```

## Verified (smoke test, 2026-06-28)
- All routes return correct status codes (/, /api/status, /api/search,
  /api/watchlist, /api/portfolio, /api/quotes→401 when not authed, /login→302).
- Trade logic: buy averages, sell reduces cash/qty, oversell blocked, index
  trade blocked, reset works.
- Live Fyers calls NOT yet tested end-to-end (needs a real browser login on
  Fyers to obtain the access token). Once logged in, `/api/quotes` and
  `/api/depth` should return live data.

## TODO / known gaps
- Real-time streaming is implemented (Fyers data_ws + SSE). When the market
  is **closed** (weekends / after-hours) no ticks arrive — the UI shows the
  last snapshot fetched via `/api/quotes`. Ticks resume when the market opens.
- No historical charting.
- `secret_id` is a raw secret in `env.config` — keep it out of version control.