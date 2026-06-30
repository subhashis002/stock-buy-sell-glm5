"""Shared symbol-mapping helpers used by both app.py and stream.py.

The NSE_FO_stock.csv lists symbols like SBIN, RELIANCE, NIFTY.
Fyers expects exchange-qualified symbols like NSE:SBIN-EQ (equities)
and NSE:NIFTY50-INDEX (indices). These helpers convert between the two.
"""

INDEX_SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}
INDEX_MAP = {
    "NIFTY": "NSE:NIFTY50-INDEX",
    "BANKNIFTY": "NSE:NIFTYBANK-INDEX",
    "FINNIFTY": "NSE:FINNIFTY-INDEX",
    "MIDCPNIFTY": "NSE:NIFTYMIDCAP-INDEX",
    "NIFTYNXT50": "NSE:NIFTYNEXT50-INDEX",
}
# Reverse map: fyers index symbol -> csv symbol
INDEX_MAP_REV = {v: k for k, v in INDEX_MAP.items()}


def to_fyers_symbol(csv_symbol: str) -> str:
    """CSV symbol -> Fyers symbol.

    Equities/indices use the short form (SBIN, NIFTY) and are expanded to
    NSE:SBIN-EQ / NSE:NIFTY50-INDEX. F&O contracts are already full Fyers
    symbols (NSE:BANKNIFTY26JUNFUT), so they pass through unchanged.
    """
    sym = csv_symbol.upper().strip()
    if sym in INDEX_MAP:
        return INDEX_MAP[sym]
    if sym.startswith("NSE:"):
        return sym  # already a full Fyers symbol (F&O contract)
    return f"NSE:{sym}-EQ"


def fyers_to_csv(fyers_symbol: str) -> str:
    """Fyers symbol -> CSV symbol (the inverse of to_fyers_symbol).

    Indices map back to their short name; equities (…-EQ) strip to the short
    symbol; everything else (F&O contracts) is returned as the full NSE:…
    symbol, since that's the unique identifier the UI/quotes/stream use.
    """
    if fyers_symbol in INDEX_MAP_REV:
        return INDEX_MAP_REV[fyers_symbol]
    s = fyers_symbol
    if s.endswith("-EQ"):
        return s[len("NSE:"):-3] if s.startswith("NSE:") else s[:-3]
    return s


def is_index(csv_symbol: str) -> bool:
    return csv_symbol.upper().strip() in INDEX_SYMBOLS