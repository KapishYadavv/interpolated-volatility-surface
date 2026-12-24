"""Background worker: owns the data source, rebuilds the surface on a timer."""

from __future__ import annotations

import logging
import time
import traceback
from dataclasses import dataclass, replace
from datetime import date

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ..core.chain import ChainSnapshot
from ..core.readings import CMMetrics, Reading, build_readings, constant_maturity
from ..core.surface import SurfaceConfig, SurfaceResult, build_surface
from ..core.timeutil import now_ist
from ..data.broker import BrokerError, Session, TokenExpired, broker_info
from ..data.history import HistoryStore
from ..data.instruments import InstrumentMaster, KiteInstrumentMaster
from ..data.kite_api import KiteClient
from ..data.source import DemoSource, KiteSource, Source, UpstoxSource
from ..data.upstox_api import UpstoxClient

log = logging.getLogger(__name__)
HISTORY_EVERY_S = 60.0


@dataclass
class Payload:
    result: SurfaceResult
    snapshot: ChainSnapshot
    readings: list[Reading]
    cm30: CMMetrics | None
    compute_ms: float
    state: str
    message: str
    two_sided_share: float
    config: SurfaceConfig


class Worker(QObject):
    ready = Signal(str, list)            # source kind, [(id, label)]
    expiries = Signal(str, list)         # underlying id, [datetime]
    updated = Signal(object)             # Payload
    status = Signal(str, str)            # state, message
    failed = Signal(str)
    expired = Signal()
    profile = Signal(str)                # user name

    def __init__(self):
        super().__init__()
        self.source: Source | None = None
        self.cfg = SurfaceConfig()
        self.timer: QTimer | None = None
        self.prev: SurfaceResult | None = None
        self.und_id: str | None = None
        self.paused = False
        self.history = None
        self.hist_rows: list[dict] = []
        self.hist_for = None
        self.last_hist_write = 0.0
        self.masters: dict[str, InstrumentMaster] = {}

    @Slot()
    def start(self):
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        try:
            self.history = HistoryStore()
        except Exception as exc:  # noqa: BLE001 - history is optional
            log.warning("history store unavailable: %s", exc)

    # -------------------------------------------------------------- setup ----

    def _swap_source(self, src: Source):
        if self.source is not None:
            self.source.close()
        self.source, self.prev, self.und_id = src, None, None

    @Slot()
    def init_demo(self):
        self._swap_source(DemoSource())
        self.ready.emit("demo", self.source.underlyings())

    @Slot(object)
    def init_broker(self, sess: Session):
        name = broker_info(sess.broker).name
        try:
            if sess.broker == "kite":
                client = KiteClient(sess.api_key, sess.access_token)
                master, source = KiteInstrumentMaster(client), KiteSource
            else:
                client = UpstoxClient(sess.access_token)
                master, source = self.masters.get("upstox") or InstrumentMaster(), UpstoxSource
            self.status.emit("connecting", f"Checking {name} session...")
            prof = client.profile() or {}
            self.profile.emit(prof.get("user_name") or prof.get("user_id") or "")
            master.load(progress=lambda m: self.status.emit("connecting", m))
            self.masters[sess.broker] = master
            self._swap_source(source(client, master))
            self.ready.emit(source.kind, self.source.underlyings())
        except TokenExpired:
            self.expired.emit()
        except BrokerError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - e.g. no internet for the contract list
            log.error(traceback.format_exc())
            self.failed.emit(f"Could not load the contract list from {name}: {exc}")

    @Slot(str)
    def list_expiries(self, und_id: str):
        if self.source:
            self.expiries.emit(und_id, self.source.expiries(und_id))

    @Slot(str, list)
    def open(self, und_id: str, expiries: list):
        if self.source is None:
            return
        self.status.emit("connecting", f"Loading {und_id} option chain...")
        try:
            self.source.open(und_id, sorted(expiries))
        except TokenExpired:
            self.expired.emit()
            return
        except BrokerError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            log.error(traceback.format_exc())
            self.failed.emit(f"Could not load {und_id}: {exc}")
            return
        self.und_id, self.prev = und_id, None
        self.tick()

    @Slot(object)
    def set_config(self, cfg: SurfaceConfig):
        self.cfg = cfg
        self.prev = None

    @Slot(int)
    def set_interval(self, ms: int):
        if self.timer:
            self.timer.setInterval(max(250, ms))

    @Slot(bool)
    def set_paused(self, paused: bool):
        self.paused = paused

    @Slot()
    def shutdown(self):
        if self.timer:
            self.timer.stop()
        if self.source:
            self.source.close()

    # --------------------------------------------------------------- loop ----

    def _history(self, ctx: dict) -> list[dict]:
        if self.source.kind == "demo":
            return ctx.get("history", [])
        key = (self.und_id, date.today())
        if self.history is not None and self.hist_for != key:
            self.hist_rows, self.hist_for = self.history.load(self.und_id), key
        return self.hist_rows

    @Slot()
    def tick(self):
        if self.source is None or self.und_id is None or self.paused:
            return
        try:
            self.source.poll()
            state, msg = self.source.status()
            if state == "expired":
                self.expired.emit()
                self.paused = True
                return
            snap = self.source.snapshot()
            if snap is None:
                return
            t0 = time.perf_counter()
            res = build_surface(snap, self.cfg, now=now_ist(), prev=self.prev)
            self.prev = res
            cm30 = constant_maturity(res, 30.0)
            ctx = self.source.context()
            hist = self._history(ctx)
            closes = [c for _, c in ctx.get("closes", [])]
            readings = build_readings(res, cm30, hist, ctx.get("vix"), closes)
            ms = (time.perf_counter() - t0) * 1000

            quotes = [np.concatenate([e.call_bid, e.put_bid]) for e in snap.expiries]
            allq = np.concatenate(quotes) if quotes else np.array([])
            share = float(np.mean(allq > 0)) if allq.size else 0.0

            if (self.source.kind != "demo" and cm30 is not None and self.history is not None
                    and time.monotonic() - self.last_hist_write > HISTORY_EVERY_S and share > 0.2):
                self.history.record(self.und_id, now_ist().date(), cm30.atm_iv, cm30.rr25, cm30.bf25, snap.spot)
                self.last_hist_write = time.monotonic()

            self.updated.emit(Payload(res, snap, readings, cm30, ms, state, msg, share, replace(self.cfg)))
        except TokenExpired:
            self.expired.emit()
            self.paused = True
        except Exception as exc:  # noqa: BLE001 - keep the loop alive, report once
            log.error(traceback.format_exc())
            self.status.emit("error", f"Calculation error: {exc}")
