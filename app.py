"""
Stock Buy/Sell Simulator - Flask Backend
=========================================

Real-time market data is fetched from the Fyers API v3.
Buy/Sell orders are SIMULATED (no real orders are placed) and tracked
locally in portfolio.json.

Authentication flow (OAuth2 authorization-code, per Fyers API v3):
  1. User clicks "Login to Fyers"  -> GET /login
  2. Backend builds an auth-code URL (SessionModel.generate_authcode)
     and redirects the browser to Fyers' login page.
  3. After login Fyers redirects to redirect_url (env.config ->
     http://127.0.0.1:5000/auth) with ?auth_code=...&state=...
  4. GET /auth exchanges the auth_code for an access_token
     (SessionModel.set_token + generate_token), persists it to
     fyers_session.json and redirects back to /.

Run:  venv/Scripts/python.exe app.py
"""

import os
import json
import csv
import time
import queue
from pathlib import Path
from urllib.parse import urlencode

from flask import Flask, request, jsonify, render_template, redirect, url_for
from flask import Response

from fyers_apiv3 import fyersModel

from symbols import to_fyers_symbol, is_index, INDEX_SYMBOLS, INDEX_MAP
from stream import stream
from symindex import index as sym_index

# --------------------------------------------------------------------------- #
# Paths & constants
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / "env.config"
CSV_FILE = BASE_DIR / "NSE_FO_stock.csv"
SESSION_FILE = BASE_DIR / "fyers_session.json"
WATCHLIST_FILE = BASE_DIR / "watchlist.json"
PORTFOLIO_FILE = BASE_DIR / "portfolio.json"

STARTING_CAPITAL = 1_000_000.0  # Rs. 10,00,000 virtual money to start with

# Order products and their buying-power leverage.
#   CNC      -> carry-forward, no leverage (margin = full notional)
#   Intraday -> 5X leverage (margin = notional/5); must be squared off same day
#   MTF      -> 4X leverage (margin = notional/4); 0.04%/day charged on funded
# Canonical names (case-insensitive on input).
PRODUCT_CANON = {"CNC": "CNC", "INTRADAY": "Intraday", "MTF": "MTF"}
PRODUCTS = tuple(PRODUCT_CANON.values())  # ("CNC", "Intraday", "MTF")
LEVERAGE = {"CNC": 1, "Intraday": 5, "MTF": 4}
MTF_DAILY_RATE = 0.0004  # 0.04% per day on the funded (borrowed) amount

app = Flask(__name__, template_folder="templates", static_folder="static")


# --------------------------------------------------------------------------- #
# Config loading
# --------------------------------------------------------------------------- #
def load_env_config(path: Path) -> dict:
    """Parse the simple key=value env.config file."""
    cfg = {}
    if not path.exists():
        return cfg
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip()
    return cfg


CONFIG = load_env_config(ENV_FILE)
APP_ID = CONFIG.get("app_id", "")
SECRET_ID = CONFIG.get("secret_id", "")
REDIRECT_URL = CONFIG.get("redirect_url", "http://127.0.0.1:5000/auth")


# --------------------------------------------------------------------------- #
# Symbol helpers
# --------------------------------------------------------------------------- #
def load_nse_symbols() -> list:
    """Read the list of tradable/watchable symbols from the CSV."""
    symbols = []
    if CSV_FILE.exists():
        with open(CSV_FILE, newline="") as f:
            reader = csv.reader(f)
            for row in reader:
                if row and row[0].strip():
                    symbols.append(row[0].strip())
    return symbols


NSE_SYMBOLS = load_nse_symbols()

# Seed the live symbol index with the offline equity list so /api/search and
# validation work instantly at startup; a background refresh replaces it with
# the full NSE_CM.csv list (~9.7k symbols) and loads F&O (NSE_FO.csv) daily.
if not sym_index.equities:
    sym_index.equities = sorted(set(NSE_SYMBOLS))


def flatten_quote(item: dict) -> dict:
    """Fyers wraps quote fields under a `v` key: {n: symbol, v: {lp, chp, ...}}.
    Flatten so callers can read item['lp'] directly."""
    if isinstance(item, dict) and isinstance(item.get("v"), dict):
        flat = dict(item["v"])
        flat["n"] = item.get("n")
        flat["s"] = item.get("s")
        return flat
    return item


# --------------------------------------------------------------------------- #
# Fyers session / client management
# --------------------------------------------------------------------------- #
def save_session(token: str) -> None:
    SESSION_FILE.write_text(json.dumps({
        "access_token": token,
        "client_id": APP_ID,
        "saved_at": int(time.time()),
    }))


def load_session() -> str:
    if SESSION_FILE.exists():
        try:
            return json.loads(SESSION_FILE.read_text()).get("access_token", "")
        except Exception:
            return ""
    return ""


def clear_session() -> None:
    if SESSION_FILE.exists():
        SESSION_FILE.unlink()


def get_fyers():
    """Return an authenticated FyersModel instance, or None if not logged in."""
    token = load_session()
    if not token or not APP_ID:
        return None
    return fyersModel.FyersModel(
        token=token,
        is_async=False,
        client_id=APP_ID,
        log_path="",
    )


def build_session_model():
    return fyersModel.SessionModel(
        client_id=APP_ID,
        secret_key=SECRET_ID,
        redirect_uri=REDIRECT_URL,
        response_type="code",
        grant_type="authorization_code",
    )


# --------------------------------------------------------------------------- #
# Watchlist persistence
# --------------------------------------------------------------------------- #
def load_watchlist() -> list:
    if WATCHLIST_FILE.exists():
        try:
            return json.loads(WATCHLIST_FILE.read_text())
        except Exception:
            return []
    return []


def save_watchlist(wl: list) -> None:
    WATCHLIST_FILE.write_text(json.dumps(wl, indent=2))


# --------------------------------------------------------------------------- #
# Portfolio persistence (simulated trades)
# --------------------------------------------------------------------------- #
def default_portfolio() -> dict:
    return {
        "cash": STARTING_CAPITAL,
        "holdings": {},   # "fyers_symbol::product" -> {symbol, product, qty, avg_price, margin, funded}
        "trades": [],     # list of trade dicts
    }


def migrate_portfolio(p: dict) -> bool:
    """Bring old holdings (keyed by bare fyers_symbol, no margin/funded/product)
    up to the new schema. Returns True if anything was rewritten."""
    changed = False
    holdings = p.get("holdings", {})
    new = {}
    for key, h in holdings.items():
        if "::" not in key:
            # Old-style holding -> treat as CNC, fully funded by the user.
            key = key + "::CNC"
            h.setdefault("product", "CNC")
            h.setdefault("fyers_symbol", key.split("::")[0])
            h.setdefault("margin", h["avg_price"] * h["qty"])
            h.setdefault("funded", 0.0)
            changed = True
        else:
            h.setdefault("product", "CNC")
            h.setdefault("margin", h["avg_price"] * h["qty"])
            h.setdefault("funded", 0.0)
        new[key] = h
    p["holdings"] = new
    return changed


def load_portfolio() -> dict:
    if PORTFOLIO_FILE.exists():
        try:
            p = json.loads(PORTFOLIO_FILE.read_text())
        except Exception:
            return default_portfolio()
        if migrate_portfolio(p):
            save_portfolio(p)
        return p
    p = default_portfolio()
    save_portfolio(p)
    return p


def save_portfolio(p: dict) -> None:
    PORTFOLIO_FILE.write_text(json.dumps(p, indent=2))


def accrue_interest(p: dict) -> float:
    """Charge MTF funding interest (0.04%/day) on outstanding borrowed
    amounts since the last accrual. Deducts from cash and logs a trade.
    Returns the total charged (0 if nothing was due)."""
    now = time.time()
    charged = 0.0
    for key, h in p["holdings"].items():
        if h.get("product") != "MTF" or h.get("funded", 0) <= 0:
            continue
        last = h.get("last_interest")
        if last is None:
            h["last_interest"] = now
            continue
        days = (now - last) / 86400.0
        if days <= 0:
            continue
        c = h["funded"] * MTF_DAILY_RATE * days
        if c <= 0:
            continue
        p["cash"] -= c
        h["last_interest"] = now
        charged += c
        p["trades"].append({
            "symbol": h["symbol"],
            "fyers_symbol": h.get("fyers_symbol", key.split("::")[0]),
            "action": "interest",
            "product": "MTF",
            "qty": 0,
            "price": 0,
            "notional": round(c, 2),
            "time": int(now),
        })
    return charged


# --------------------------------------------------------------------------- #
# Routes - pages
# --------------------------------------------------------------------------- #
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/login")
def login():
    """Redirect the user to Fyers' login page to get an auth code."""
    if not APP_ID or not SECRET_ID:
        return ("env.config is missing app_id / secret_id. "
                "Please fill it in and restart.", 500)
    session = build_session_model()
    auth_url = session.generate_authcode()
    return redirect(auth_url)


@app.route("/auth")
def auth_callback():
    """Fyers redirects here with ?auth_code=...&state=... Exchange for token."""
    auth_code = request.args.get("auth_code")
    state = request.args.get("state")
    if not auth_code:
        return ("Missing auth_code in callback. "
                "Did you deny the login?", 400)
    session = build_session_model()
    session.set_token(auth_code)
    try:
        resp = session.generate_token()
    except Exception as e:
        return f"Error generating access token: {e}", 500

    if not isinstance(resp, dict) or "access_token" not in resp:
        return f"Failed to get access token: {resp}", 500

    save_session(resp["access_token"])
    maybe_start_stream()
    return redirect("/?auth=success")


@app.route("/api/logout", methods=["POST"])
def logout():
    clear_session()
    return jsonify({"ok": True})


def maybe_start_stream():
    """Start the real-time data socket if we have a valid token."""
    token = load_session()
    if token:
        stream.start(token, load_watchlist())


@app.route("/api/status")
def status():
    token = load_session()
    fyers = get_fyers()
    profile = None
    if fyers:
        try:
            prof = fyers.get_profile()
            if prof and prof.get("s") == "ok":
                profile = prof.get("data")
        except Exception:
            profile = None
        maybe_start_stream()
    return jsonify({
        "authenticated": bool(token) and fyers is not None,
        "app_id": APP_ID,
        "redirect_url": REDIRECT_URL,
        "profile": profile,
    })


# --------------------------------------------------------------------------- #
# Routes - market data
# --------------------------------------------------------------------------- #
@app.route("/api/search")
def search():
    """Search within a segment (equity / futures / options) for csv symbols
    whose name contains `q` (case-insensitive). Equity results are short
    symbols (TCS); F&O results are full Fyers symbols (NSE:BANKNIFTY26JUNFUT).
    """
    segment = (request.args.get("segment") or "equity").strip().lower()
    if segment not in ("equity", "futures", "options"):
        segment = "equity"
    q = request.args.get("q", "").upper().strip()
    lst = sym_index.list_for(segment)
    loading = not sym_index.loaded(segment)
    if not q:
        # Equity: show a few popular names for an empty query (as before).
        # F&O: require a query (the lists are huge and unranked).
        results = lst[:20] if segment == "equity" else []
        return jsonify({"results": results, "segment": segment,
                        "loading": loading, "count": len(results)})
    matches = [s for s in lst if q in s.upper()]
    # If this segment's data is past its TTL, kick a background refresh so a
    # long-running app keeps F&O current without a restart.
    sym_index.maybe_refresh_async()
    return jsonify({"results": matches[:50], "segment": segment,
                    "loading": loading, "count": len(matches)})


@app.route("/api/quotes")
def quotes():
    """Get quotes for a comma-separated list of CSV symbols."""
    symbols_param = request.args.get("symbols", "")
    if not symbols_param:
        return jsonify({"s": "ok", "d": []})
    csv_syms = [s.strip() for s in symbols_param.split(",") if s.strip()]
    fyers_syms = [to_fyers_symbol(s) for s in csv_syms]
    fyers = get_fyers()
    if not fyers:
        return jsonify({"s": "error", "message": "Not authenticated"}), 401
    resp = fyers.quotes({"symbols": ",".join(fyers_syms)})
    # Flatten the nested `v` and attach the original CSV symbol + index flag.
    if isinstance(resp, dict) and resp.get("s") == "ok":
        for i, item in enumerate(resp.get("d", [])):
            flat = flatten_quote(item)
            fsym = flat.get("n", "")
            csv_sym = next((c for c in csv_syms
                            if to_fyers_symbol(c) == fsym),
                           fsym.replace("NSE:", "").replace("-EQ", ""))
            flat["csv_symbol"] = csv_sym
            flat["is_index"] = is_index(csv_sym)
            resp["d"][i] = flat
    return jsonify(resp)


@app.route("/api/depth")
def depth():
    csv_sym = request.args.get("symbol", "").strip()
    if not csv_sym:
        return jsonify({"s": "error", "message": "symbol required"}), 400
    fyers = get_fyers()
    if not fyers:
        return jsonify({"s": "error", "message": "Not authenticated"}), 401
    resp = fyers.depth({
        "symbol": to_fyers_symbol(csv_sym),
        "ohlcv_flag": "1",
    })
    return jsonify(resp)


@app.route("/api/account")
def account():
    """Profile + funds (live from Fyers)."""
    fyers = get_fyers()
    if not fyers:
        return jsonify({"s": "error", "message": "Not authenticated"}), 401
    prof = fyers.get_profile()
    funds = fyers.funds()
    return jsonify({"profile": prof, "funds": funds})


@app.route("/api/stream")
def sse_stream():
    """Server-Sent Events: pushes real-time ticks from the Fyers data socket."""
    token = load_session()
    if not token:
        return jsonify({"s": "error", "message": "Not authenticated"}), 401
    maybe_start_stream()

    q = stream.register()

    def gen():
        try:
            # Send an initial hello so the browser knows the stream is live.
            yield "event: hello\ndata: {\"type\":\"hello\"}\n\n"
            while True:
                try:
                    msg = q.get(timeout=15)
                    yield f"data: {json.dumps(msg)}\n\n"
                except queue.Empty:
                    # keep the connection alive
                    yield ": heartbeat\n\n"
        finally:
            stream.unregister(q)

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no",
                             "Connection": "keep-alive"})


# --------------------------------------------------------------------------- #
# Routes - watchlist
# --------------------------------------------------------------------------- #
@app.route("/api/watchlist", methods=["GET", "POST", "DELETE"])
def watchlist():
    if request.method == "GET":
        return jsonify({"watchlist": load_watchlist()})

    data = request.get_json(silent=True) or {}
    symbol = (data.get("symbol") or "").upper().strip()
    if not symbol:
        return jsonify({"ok": False, "message": "symbol required"}), 400

    wl = load_watchlist()
    if request.method == "POST":
        if symbol not in sym_index.all_symbols():
            return jsonify({"ok": False,
                            "message": "Symbol not in NSE list"}), 400
        if symbol not in wl:
            wl.append(symbol)
            save_watchlist(wl)
        stream.set_symbols(wl)
        return jsonify({"ok": True, "watchlist": wl})

    if request.method == "DELETE":
        wl = [s for s in wl if s != symbol]
        save_watchlist(wl)
        stream.set_symbols(wl)
        return jsonify({"ok": True, "watchlist": wl})


# --------------------------------------------------------------------------- #
# Routes - simulated trading
# --------------------------------------------------------------------------- #
@app.route("/api/portfolio")
def portfolio_get():
    p = load_portfolio()
    # Accrue MTF funding charges first (may reduce cash), then enrich.
    charged = accrue_interest(p)
    fyers = get_fyers()
    if fyers and p["holdings"]:
        fsyms = sorted({k.split("::")[0] for k in p["holdings"]})
        try:
            resp = fyers.quotes({"symbols": ",".join(fsyms)})
            if isinstance(resp, dict) and resp.get("s") == "ok":
                ltp_map = {}
                for item in resp.get("d", []):
                    flat = flatten_quote(item)
                    ltp_map[flat.get("n")] = flat.get("lp")
                for key, h in p["holdings"].items():
                    lp = ltp_map.get(key.split("::")[0])
                    if lp is not None:
                        h["ltp"] = lp
                        h["pnl"] = (lp - h["avg_price"]) * h["qty"]
        except Exception:
            pass
    if charged > 0:
        save_portfolio(p)
    return jsonify(p)


@app.route("/api/trade", methods=["POST"])
def trade():
    """Simulated buy/sell with product type (CNC / Intraday / MTF).

    Body: {symbol, action: buy|sell, qty, product?, price?}
      product defaults to "CNC".
      price is optional; if omitted the live LTP is fetched.

    Leverage: Intraday=5X, MTF=4X, CNC=1X. Only `notional/leverage` of cash
    (the margin) is locked; the rest (`funded`) is borrowed. On sell the
    borrowed portion is repaid from the sale proceeds. MTF accrues 0.04%/day
    on the outstanding `funded` (see accrue_interest).
    """
    data = request.get_json(silent=True) or {}
    csv_sym = (data.get("symbol") or "").upper().strip()
    action = (data.get("action") or "").lower()
    product = PRODUCT_CANON.get((data.get("product") or "CNC").upper())
    try:
        qty = int(data.get("qty", 0))
    except (TypeError, ValueError):
        qty = 0

    if action not in ("buy", "sell"):
        return jsonify({"ok": False, "message": "action must be buy/sell"}), 400
    if qty <= 0:
        return jsonify({"ok": False, "message": "qty must be positive"}), 400
    if csv_sym not in sym_index.all_symbols():
        return jsonify({"ok": False, "message": "invalid symbol"}), 400
    if is_index(csv_sym):
        return jsonify({"ok": False,
                        "message": "Cannot trade an index"}), 400
    if product is None:
        return jsonify({"ok": False, "message": f"product must be one of {PRODUCTS}"}), 400

    fsym = to_fyers_symbol(csv_sym)
    hkey = f"{fsym}::{product}"

    # Determine execution price.
    price = data.get("price")
    if price is None:
        fyers = get_fyers()
        if not fyers:
            return jsonify({"ok": False, "message": "Not authenticated"}), 401
        resp = fyers.quotes({"symbols": fsym})
        if not (isinstance(resp, dict) and resp.get("s") == "ok" and resp["d"]):
            return jsonify({"ok": False, "message": "no quote available"}), 502
        price = flatten_quote(resp["d"][0]).get("lp")
        if price is None:
            return jsonify({"ok": False, "message": "no LTP available"}), 502
    try:
        price = float(price)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "invalid price"}), 400

    p = load_portfolio()
    accrue_interest(p)  # settle funding charges before this trade
    notional = price * qty
    leverage = LEVERAGE[product]

    if action == "buy":
        margin = notional / leverage          # cash the user must put up
        funded = notional - margin            # borrowed amount (0 for CNC)
        if margin > p["cash"] + 1e-6:
            return jsonify({"ok": False,
                            "message": f"Insufficient cash for {product} "
                                       f"({leverage}X) margin. "
                                       f"Need ₹{margin:.2f}, "
                                       f"have ₹{p['cash']:.2f}"}), 400
        p["cash"] -= margin
        h = p["holdings"].setdefault(hkey, {
            "symbol": csv_sym, "fyers_symbol": fsym, "product": product,
            "qty": 0, "avg_price": 0.0, "margin": 0.0, "funded": 0.0,
        })
        new_qty = h["qty"] + qty
        h["avg_price"] = ((h["avg_price"] * h["qty"]) + notional) / new_qty
        h["margin"] += margin
        h["funded"] += funded
        if product == "MTF" and "last_interest" not in h:
            h["last_interest"] = time.time()
        h["qty"] = new_qty
    else:  # sell
        h = p["holdings"].get(hkey)
        if not h or h["qty"] < qty:
            avail = h["qty"] if h else 0
            return jsonify({"ok": False,
                            "message": f"Insufficient {product} holdings. "
                                       f"Have {avail}, want to sell {qty}"}), 400
        # Repay the borrowed portion for the shares being sold; the rest of
        # the sale proceeds come back to cash.
        ratio = qty / h["qty"]
        funded_repay = h["funded"] * ratio
        p["cash"] += notional - funded_repay
        h["margin"] -= h["margin"] * ratio
        h["funded"] -= funded_repay
        h["qty"] -= qty
        if h["qty"] == 0:
            del p["holdings"][hkey]

    p["trades"].append({
        "symbol": csv_sym,
        "fyers_symbol": fsym,
        "action": action,
        "product": product,
        "qty": qty,
        "price": price,
        "notional": notional,
        "time": int(time.time()),
    })
    save_portfolio(p)
    return jsonify({"ok": True, "portfolio": p})


@app.route("/api/reset", methods=["POST"])
def reset_portfolio():
    p = default_portfolio()
    save_portfolio(p)
    return jsonify({"ok": True, "portfolio": p})


@app.route("/api/funds", methods=["POST"])
def add_funds():
    """Add virtual cash to the simulator portfolio.
    Body: {amount: number} (positive)."""
    data = request.get_json(silent=True) or {}
    try:
        amount = float(data.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        return jsonify({"ok": False, "message": "amount must be positive"}), 400
    p = load_portfolio()
    p["cash"] += amount
    save_portfolio(p)
    return jsonify({"ok": True, "cash": p["cash"]})


# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    # Parse any existing instrument cache into memory instantly (no network),
    # then kick a background refresh of the live symbol lists (CM monthly,
    # FO daily) so a stale/absent cache is updated without blocking startup.
    sym_index.load_from_cache()
    sym_index.maybe_refresh_async()
    print("=" * 60)
    print(" Stock Buy/Sell Simulator")
    print(" Fyers app_id:", APP_ID or "(missing - check env.config)")
    print(" Redirect URL:", REDIRECT_URL)
    print(f" Symbols: {len(sym_index.equities)} equity, "
          f"{len(sym_index.futures)} futures, "
          f"{len(sym_index.options)} options"
          + ("" if sym_index.futures else " (F&O loading in background…)"))
    print(" Open http://127.0.0.1:5000 in your browser")
    print("=" * 60)
    app.run(host="127.0.0.1", port=5000, debug=True)