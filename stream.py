"""Real-time market data streaming via the Fyers data WebSocket.

FyersDataSocket delivers tick-by-tick updates over a WebSocket. This module
wraps it and broadcasts normalized ticks to SSE clients (one per browser tab
connected to /api/stream).

Design notes:
- FyersDataSocket is a singleton in the SDK, so we create it once per process.
- The socket runs its own background threads (ws_thread, message_thread,
  ping_thread); connect() blocks ~2s so we call it in a worker thread.
- Ticks only arrive while the market is open; when the market is closed the
  frontend still shows the last snapshot fetched via /api/quotes.
- Tick field names from the SDK differ from the quotes API (vol_traded_today
  vs volume, bid_price vs bid), so we normalize to the same shape the
  frontend already consumes.
"""

import json
import queue
import threading
import time
import logging

from fyers_apiv3.FyersWebsocket import data_ws

from symbols import to_fyers_symbol, fyers_to_csv, is_index

log = logging.getLogger("fyers_stream")


class StreamManager:
    def __init__(self):
        self.socket = None
        self.token = None
        self.started = False
        self.subscribed = set()          # fyers symbols currently subscribed
        self.pending_symbols = set()     # symbols to subscribe once connected
        self.clients = []                # list of queue.Queue (SSE clients)
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ clients
    def register(self) -> queue.Queue:
        q = queue.Queue()
        with self.lock:
            self.clients.append(q)
        return q

    def unregister(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def _broadcast(self, msg: dict) -> None:
        with self.lock:
            dead = []
            for q in self.clients:
                try:
                    q.put_nowait(msg)
                except Exception:
                    dead.append(q)
            for q in dead:
                if q in self.clients:
                    self.clients.remove(q)

    # ------------------------------------------------------------------ lifecycle
    def start(self, token: str, csv_symbols=None) -> None:
        """Start the socket (once) and ensure the given symbols are subscribed."""
        if not token:
            return
        self.token = token
        fyers_syms = {to_fyers_symbol(s) for s in (csv_symbols or [])}
        with self.lock:
            self.pending_symbols |= fyers_syms
        if not self.started:
            self.started = True
            t = threading.Thread(target=self._connect, daemon=True)
            t.start()
        else:
            self._apply_subscriptions()

    def _connect(self) -> None:
        try:
            self.socket = data_ws.FyersDataSocket(
                access_token=self.token,
                litemode=False,
                reconnect=True,
                on_message=self._on_message,
                on_connect=self._on_connect,
                on_error=self._on_error,
                on_close=self._on_close,
                log_path=None,
            )
            log.info("Starting Fyers data socket…")
            self.socket.connect()
        except Exception as e:
            log.exception("Stream connect failed: %s", e)
            with self.lock:
                self.started = False

    # ------------------------------------------------------------------ callbacks
    def _on_connect(self) -> None:
        log.info("Fyers data socket connected. Subscribing…")
        self._apply_subscriptions()
        self.socket.keep_running()

    def _on_message(self, response) -> None:
        # response may be a tick dict or a control message; ticks have "symbol".
        if not isinstance(response, dict):
            return
        sym = response.get("symbol")
        if not sym:
            return  # subscription acks etc.
        csv_sym = fyers_to_csv(sym)
        msg = {
            "n": sym,
            "csv_symbol": csv_sym,
            "is_index": is_index(csv_sym),
            "lp": response.get("ltp"),
            "ch": response.get("ch"),
            "chp": response.get("chp"),
            "open_price": response.get("open_price"),
            "high_price": response.get("high_price"),
            "low_price": response.get("low_price"),
            "prev_close_price": response.get("prev_close_price"),
            "volume": response.get("vol_traded_today"),
            "bid": response.get("bid_price"),
            "ask": response.get("ask_price"),
            "tt": response.get("last_traded_time"),
            "ts": int(time.time()),
        }
        self._broadcast(msg)

    def _on_error(self, message) -> None:
        log.warning("Fyers socket error: %s", message)

    def _on_close(self, message) -> None:
        log.info("Fyers socket closed: %s", message)
        with self.lock:
            self.started = False
            self.subscribed.clear()

    # ------------------------------------------------------------------ subscriptions
    def set_symbols(self, csv_symbols) -> None:
        """Set the full watchlist; subscribe new, unsubscribe removed."""
        if not self.token:
            return
        fyers_syms = {to_fyers_symbol(s) for s in csv_symbols}
        with self.lock:
            self.pending_symbols = fyers_syms
        self._apply_subscriptions()

    def _apply_subscriptions(self) -> None:
        if not self.socket:
            return
        with self.lock:
            target = set(self.pending_symbols)
            to_add = target - self.subscribed
            to_remove = self.subscribed - target
            self.subscribed = target
        try:
            if to_remove and self.socket.is_connected():
                self.socket.unsubscribe(symbols=list(to_remove),
                                        data_type="SymbolUpdate")
            if to_add and self.socket.is_connected():
                self.socket.subscribe(symbols=list(to_add),
                                      data_type="SymbolUpdate")
        except Exception as e:
            log.warning("Subscription update failed: %s", e)


# Module-level singleton used by app.py
stream = StreamManager()