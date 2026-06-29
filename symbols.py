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
    """CSV symbol (e.g. SBIN, NIFTY) -> Fyers symbol (NSE:SBIN-EQ)."""
    sym = csv_symbol.upper().strip()
    if sym in INDEX_MAP:
        return INDEX_MAP[sym]
    return f"NSE:{sym}-EQ"


def fyers_to_csv(fyers_symbol: str) -> str:
    """Fyers symbol (NSE:SBIN-EQ / NSE:NIFTY50-INDEX) -> CSV symbol."""
    if fyers_symbol in INDEX_MAP_REV:
        return INDEX_MAP_REV[fyers_symbol]
    s = fyers_symbol.replace("NSE:", "")
    if s.endswith("-EQ"):
        s = s[:-3]
    return s


def is_index(csv_symbol: str) -> bool:
    return csv_symbol.upper().strip() in INDEX_SYMBOLS