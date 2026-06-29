# Stock Buy/Sell Simulator

A local web app that fetches **real-time market data from the Fyers API v3**
and lets you **simulate** buying and selling stocks with virtual money.
No real orders are ever placed — trades are recorded locally.

Frontend: HTML + CSS + vanilla JavaScript. Backend: Python + Flask.

## 1. Prerequisites
- Python 3.10+ (built/tested on 3.14)
- A Fyers API app registered at https://myapi.fyers.in/dashboard/
  with its **redirect URL** set to `http://127.0.0.1:5000/auth`

## 2. Configure credentials
`env.config` already exists in the project root and is read by the backend:
```
app_id=WLPDG2XSRK-100
secret_id=CV8V576OIN
redirect_url=http://127.0.0.1:5000/auth
```
Replace with your own Fyers app credentials if needed.

## 3. Create the Python environment & install deps
```bash
python -m venv venv
# Windows:
venv\Scripts\python.exe -m pip install -r requirements.txt
# macOS/Linux:
venv/bin/python -m pip install -r requirements.txt
```

## 4. Run
```bash
venv\Scripts\python.exe app.py      # Windows
# venv/bin/python app.py           # macOS/Linux
```
Open http://127.0.0.1:5000 in your browser.

## 5. First-time login
1. Click **Login to Fyers** in the top bar.
2. You'll be redirected to Fyers; log in with your Fyers account and approve.
3. Fyers redirects back to `http://127.0.0.1:5000/auth`, the backend exchanges
   the auth code for an access token, and you're returned to the app.
4. The token is saved in `fyers_session.json` and reused across restarts for
   the rest of the trading day. Click **Logout** to clear it.

## 6. Using the app
- **Search**: type a stock name (from `NSE_FO_stock.csv`) in the search box,
  click **+** to add it to the watchlist.
- **Watchlist** (left pane): live prices update every 5 seconds. Click a row to
  open it in the center. Indices (NIFTY, BANKNIFTY, etc.) show an `IDX` badge
  and are watch-only.
- **Trade** (center): enter a quantity, optionally override the price (defaults
  to live LTP), then **BUY** or **SELL**. Trades are simulated.
- **Holdings** (right pane): your positions with live P&L, plus a trade history.
- **Reset**: clears the portfolio back to the ₹10,00,000 starting cash.

## Project layout
See **LOG.md** for a detailed, always-up-to-date description of the code
structure (it's the file to read first when continuing this project).

## Notes / limitations
- Buy/Sell is **simulated** — real Fyers order placement is intentionally not
  implemented.
- Market data updates via 5-second polling (not websocket streaming).
- `env.config`, `fyers_session.json`, `portfolio.json`, `watchlist.json` and
  `venv/` are local-only — keep them out of version control (see `.gitignore`).