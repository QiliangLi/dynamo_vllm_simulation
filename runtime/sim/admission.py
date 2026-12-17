"""纯请求级准入：只消费已到达画像和可见反馈，不导入引擎或路由代码。"""

from dataclasses import dataclass, asdict
import math

from sim.request_profile import RequestProfile


@dataclass
class AdmissionRecord:
    profile: RequestProfile
    state: str = "QUEUED"
    worker_id: int | None = None
    reserved_s: float | None = None
    submitted_s: float | None = None
    first_token_s: float | None = None
    finish_s: float | None = None
    lease_open: bool = False
    lease_release_reason: str | None = None
    no_external_load: bool = False
    load_submit_s: float | None = None
    load_done_s: float | None = None
    submitted_read_bytes: int = 0
    load_attempts: int = 0


@dataclass(frozen=True)
class AdmissionSnapshot:
    now_s: float
    threshold_version: int
    heavy_threshold_Bps: float | None
    heavy_cap: int | None
    heavy_held: int
    pending_ids: tuple[str, ...]


class AdmissionController:
    def __init__(self, config):
        self.c = dict(config)
        self.records = {}
        self.pending = set()
        self.threshold_version = 0
        self.theta = self.cap = None
        self.logs = []
        self.seen_events = set()
        self.invalid_reasons = set()
        self.experiment_pressures = None
        self.experiment_ids = set()

    def _log(self, event, now_s, **values):
        self.logs.append({"t": now_s, "event": event, **values})

    def is_heavy(self, profile):
        return self.theta is not None and profile.pressure_Bps > 0 and profile.pressure_Bps >= self.theta

    @property
    def held(self):
        return sum(r.lease_open and self.is_heavy(r.profile) for r in self.records.values())

    def on_arrivals(self, profiles, now_s):
        """同刻全部到达作为一次原子更新；历史含已完成请求，不含未来请求。"""
        profiles = list(profiles)
        if not profiles:
            return
        if len({p.request_id for p in profiles}) != len(profiles):
            raise ValueError("duplicate arrivals")
        if any(p.request_id in self.records or p.arrival_s > now_s for p in profiles):
            raise ValueError("duplicate or future arrival")
        old_held = self.held
        for p in profiles:
            self.records[p.request_id] = AdmissionRecord(p)
            self.pending.add(p.request_id)
            self._log("request_arrived", now_s, id=p.request_id, profile=asdict(p))
        if self.experiment_pressures is None:
            xs = sorted(r.profile.pressure_Bps for r in self.records.values()
                        if r.profile.request_id not in self.experiment_ids)
        else:
            self.experiment_pressures.extend(p.pressure_Bps for p in profiles)
            xs = sorted(self.experiment_pressures)
        positive = [x for x in xs if x > 0]
        raw = xs[math.floor(self.c["quantile"] * (len(xs) - 1))]
        self.theta = (raw if raw > 0 else min(positive)) if positive else None
        self.cap = max(1, math.floor(self.c["reference_bandwidth_Bps"] / self.theta)) if self.theta else None
        if self.c.get("dev_mode", False):
            self.cap = None
        self.threshold_version += 1
        self._log("threshold_updated", now_s, threshold_version=self.threshold_version,
                  theta=self.theta, raw_quantile=raw, cap=self.cap, held=self.held,
                  held_before=old_held, history_size=len(xs),
                  reclassified_over_cap=self.cap is not None and self.held > self.cap,
                  zero_rule="minimum_positive_if_quantile_zero")

    def on_event(self, event, now_s):
        if event.visible_s > now_s:
            raise ValueError("control event is not visible yet")
        if event.event_id in self.seen_events:
            return
        r = self.records[event.request_id]
        if r.state not in ("SUBMITTED", "FINISHED") or event.worker_id != r.worker_id:
            raise ValueError("control event before submission or wrong worker")
        self.seen_events.add(event.event_id)
        kind, rid = event.kind, event.request_id
        if kind == "first_token":
            if r.first_token_s is None:
                r.first_token_s = event.occurred_s
        elif kind == "request_finished":
            r.state = "FINISHED"
            if r.finish_s is None:
                r.finish_s = event.occurred_s
        if kind in ("first_token", "request_finished") and r.lease_open:
            before = self.held
            r.lease_open = False
            r.lease_release_reason = kind
            self._log("admission_released", now_s, id=rid, reason=kind,
                      occurred_s=event.occurred_s, held_before=before, held_after=self.held,
                      threshold_version=self.threshold_version)

    def snapshot(self, now_s):
        return AdmissionSnapshot(now_s, self.threshold_version, self.theta, self.cap,
                                 self.held, tuple(sorted(self.pending)))
