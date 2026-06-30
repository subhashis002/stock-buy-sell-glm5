"""Live symbol universe sourced from Fyers' public instrument files.

Fyers publishes two multi-column, header-less CSVs:

- NSE_CM.csv  (Capital Market)  — ~9.7k equity rows, e.g.
  `…,NSE:20MICRONS-EQ,…`     (the `NSE:`-prefixed cell is the Fyers symbol).
- NSE_FO.csv  (Equity Derivatives) — ~98k futures+options rows, e.g.
  `…,<10-digit expiry epoch>,NSE:BANKNIFTY26JUNFUT,…`

We download them with on-disk caching and TTLs, parse by **detecting the
`NSE:`-prefixed column** (robust to column shifts — we never hard-code the
index), and expose three searchable lists:

- `equities`  : short csv symbols (`SBIN`, `TCS`)  — monthly refresh
- `futures`   : full Fyers symbols (`NSE:BANKNIFTY26JUNFUT`) — daily refresh
- `options`   : full Fyers symbols (`NSE:RELIANCE26JUL2500CE`) — daily refresh

F&O contracts expire; Fyers rejects queries on expired symbols, so the FO file
is refreshed daily and any row whose expiry epoch is in the past is dropped.

All refreshes run in background daemon threads — startup and /api/search never
block on the network. A stale cache is served while a refresh is in flight.
"""

import csv
import logging
import os
import re
import threading
import time
from pathlib import Path

import requests

from symbols import INDEX_MAP

log = logging.getLogger("symindex")

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "sym_cache"

CM_URL = "https://public.fyers.in/sym_details/NSE_CM.csv"
FO_URL = "https://public.fyers.in/sym_details/NSE_FO.csv"

CM_TTL = 30 * 86400      # capital market: refresh monthly
FO_TTL = 1 * 86400       # F&O: refresh daily (contracts expire)
DOWNLOAD_TIMEOUT = 30     # seconds

_EPOCH_RE = re.compile(r"^\d{10}$")     # 10-digit unix epoch (expiry column)
NSE_PREFIX = "NSE:"


class SymbolIndex:
    """Thread-safe holder of the three searchable segment lists."""

    def __init__(self):
        self.equities = []      # short symbols (SBIN, TCS, NIFTY, ...)
        self.futures = []       # full NSE:…FUT
        self.options = []       # full NSE:…CE / …PE
        self._cm_mtime = 0.0    # cache file mtime (or 0 if none)
        self._fo_mtime = 0.0
        self._lock = threading.Lock()
        self._refreshing = False

    # ------------------------------------------------------------------ cache
    @staticmethod
    def _cache_age(path: Path) -> float:
        """Seconds since the cache file was last modified, or +inf if absent."""
        if not path.exists():
            return float("inf")
        return time.time() - path.stat().st_mtime

    def _download(self, url: str, dest: Path) -> bool:
        """Download `url` into `dest` atomically (temp file + rename).

        The temp name is PID-unique so concurrent downloads (e.g. the Flask
        debug reloader's parent + child both starting up) can't clobber each
        other's temp file.
        """
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
        try:
            with requests.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
            os.replace(tmp, dest)
            log.info("Downloaded %s (%d bytes)", dest.name, dest.stat().st_size)
            return True
        except Exception as e:
            log.warning("Download failed for %s: %s", url, e)
            tmp.unlink(missing_ok=True)
            return False

    # ----------------------------------------------------------------- parse
    @staticmethod
    def _find_nse_col(row) -> int:
        """Index of the first cell starting with 'NSE:', or -1."""
        for i, cell in enumerate(row):
            if cell.startswith(NSE_PREFIX):
                return i
        return -1

    @staticmethod
    def _find_expiry(row) -> int:
        """The 10-digit-epoch expiry value in the row, or 0 if none (CM)."""
        for cell in row:
            if _EPOCH_RE.match(cell.strip()):
                try:
                    return int(cell.strip())
                except ValueError:
                    continue
        return 0

    def _parse_cm(self, path: Path) -> list:
        """Equities -> short csv symbols (strip NSE: and -EQ)."""
        out = []
        if not path.exists():
            return out
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.reader(f):
                i = self._find_nse_col(row)
                if i < 0:
                    continue
                fyers_sym = row[i].strip()
                if not fyers_sym.endswith("-EQ"):
                    continue  # equity segment only; skip -BE/-BZ/etc.
                short = fyers_sym[len(NSE_PREFIX):-3]  # strip "NSE:" and "-EQ"
                if short:
                    out.append(short)
        return sorted(set(out))

    def _parse_fo(self, path: Path) -> tuple:
        """F&O -> (futures, options); expired contracts dropped."""
        now = int(time.time())
        futures, options = [], []
        if not path.exists():
            return futures, options
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.reader(f):
                i = self._find_nse_col(row)
                if i < 0:
                    continue
                fyers_sym = row[i].strip()
                if not fyers_sym.startswith(NSE_PREFIX):
                    continue
                expiry = self._find_expiry(row)
                if expiry and expiry < now:
                    continue  # expired — Fyers won't serve it
                if fyers_sym.endswith("FUT"):
                    futures.append(fyers_sym)
                elif fyers_sym.endswith("CE") or fyers_sym.endswith("PE"):
                    options.append(fyers_sym)
        return sorted(set(futures)), sorted(set(options))

    # --------------------------------------------------------------- refresh
    def _parse_all(self) -> None:
        """Populate the in-memory lists from whatever cache files exist.

        No network. Reference assignment is atomic (GIL), so concurrent
        readers see either the old or the new list, never a torn one.
        """
        cm_path = CACHE_DIR / "NSE_CM.csv"
        fo_path = CACHE_DIR / "NSE_FO.csv"
        if cm_path.exists():
            self.equities = self._parse_cm(cm_path) + list(INDEX_MAP)
            log.info("Equities: %d", len(self.equities))
        if fo_path.exists():
            self.futures, self.options = self._parse_fo(fo_path)
            log.info("Futures: %d, Options: %d",
                     len(self.futures), len(self.options))

    def load_from_cache(self) -> None:
        """Synchronously parse existing cache files into memory (no network).

        Safe to call at startup so the lists are populated instantly when a
        cache is present. No-op (and logs nothing) if the cache is absent —
        a background refresh will download and parse it.
        """
        with self._lock:
            if self._refreshing:
                return
        self._parse_all()

    def refresh_if_stale(self, force: bool = False) -> None:
        """Re-download any cache file older than its TTL (or absent, or forced),
        then (re)parse from cache. Always parses — so a *fresh* cache still
        populates the in-memory lists on the first call.

        Thread-safe and idempotent: concurrent callers skip if a refresh is
        already running. Runs the network I/O inline (call from a worker
        thread, not a request handler).
        """
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        try:
            cm_path = CACHE_DIR / "NSE_CM.csv"
            fo_path = CACHE_DIR / "NSE_FO.csv"
            if force or self._cache_age(cm_path) > CM_TTL:
                self._download(CM_URL, cm_path)
            if force or self._cache_age(fo_path) > FO_TTL:
                self._download(FO_URL, fo_path)
            self._parse_all()
        finally:
            with self._lock:
                self._refreshing = False

    # ------------------------------------------------------------------ api
    def loaded(self, segment: str) -> bool:
        """Has the given segment been parsed into memory yet?"""
        if segment == "equity":
            return bool(self.equities)
        if segment == "futures":
            return bool(self.futures)
        if segment == "options":
            return bool(self.options)
        return False

    def list_for(self, segment: str) -> list:
        return {"equity": self.equities,
                "futures": self.futures,
                "options": self.options}.get(segment, [])

    def all_symbols(self) -> set:
        """Unified validation set across all segments."""
        return set(self.equities) | set(self.futures) | set(self.options)

    def maybe_refresh_async(self) -> None:
        """Kick a background refresh if one isn't already running AND there is
        reason to: a cache file is past its TTL / absent, or an in-memory list
        isn't loaded yet. Cheap (mtime checks only); safe to call on every
        search without spawning a thread when everything is fresh and loaded.
        """
        with self._lock:
            if self._refreshing:
                return
        cm_stale = self._cache_age(CACHE_DIR / "NSE_CM.csv") > CM_TTL
        fo_stale = self._cache_age(CACHE_DIR / "NSE_FO.csv") > FO_TTL
        needs_load = not (self.equities and self.futures and self.options)
        if not (cm_stale or fo_stale or needs_load):
            return
        t = threading.Thread(target=self.refresh_if_stale, daemon=True)
        t.start()


# Module-level singleton used by app.py
index = SymbolIndex()