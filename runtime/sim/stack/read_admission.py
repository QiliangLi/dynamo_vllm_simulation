"""Frozen arrival classification and atomic, idempotent late read permits.

All calls run on the admission service's single asyncio event-loop thread.
No await occurs inside a ledger operation. This is not a distributed database.
"""
import uuid

from sim.admission import AdmissionController



POLICIES = {'tfs'}


class FrozenClassification:
    def __init__(self, config):
        self.hints = {}
        self.permits = {}
        self.permit_keys = {}
        self.placement = config.get("placement", "gateway")
        super().__init__(config)

    def is_heavy(self, profile):
        hint = self.hints.get(profile.request_id)
        return hint["is_heavy_read"] if hint is not None else super().is_heavy(profile)

    def on_arrivals(self, profiles, now_s, *, force_light=False, experiment=None):
        profiles = list(profiles)
        if experiment:
            self.experiment_ids.update(profile.request_id for profile in profiles)
        super().on_arrivals(profiles, now_s)
        for profile in profiles:
            hint = dict(version=1,
                        is_heavy_read=(not force_light and profile.estimated_read_bytes > 0
                                       and super().is_heavy(profile)),
                        estimated_remote_read_bytes=profile.estimated_read_bytes,
                        threshold_version=self.threshold_version)
            if experiment:
                run_id, policy = experiment
                hint.update(run_id=run_id, policy=policy,
                            pressure_Bps=round(profile.pressure_Bps))
            self.hints[profile.request_id] = hint
            self._log("storage_hint_created", now_s, id=profile.request_id, hint=hint, force_light=force_light)

    def dispatch_unreserved(self, rid, now_s):
        rec = self.records[rid]
        if rec.state != "QUEUED":
            raise ValueError("request already dispatched")
        self.pending.remove(rid)
        rec.state, rec.worker_id, rec.submitted_s = "SUBMITTED", -1, now_s
        self._log("request_submitted", now_s, id=rid, worker=-1, reserved=False)

    def acquire(self, rid, worker, key, attempt, hint, now_s):
        if self.placement != "scheduler":
            raise ValueError("late permits are disabled")
        rec = self.records[rid]
        if type(worker) is not int or worker < 0 or attempt != 1 or type(attempt) is not int:
            raise ValueError("unsupported worker or load attempt")
        if not isinstance(key, str) or not key or len(key) > 256:
            raise ValueError("invalid acquisition key")
        if hint != self.hints[rid] or not hint["is_heavy_read"]:
            raise ValueError("storage_hint mismatch or unnecessary light request RPC")
        if rec.worker_id not in (-1, worker):
            raise ValueError("request worker changed")
        identity = (rid, worker, attempt, key)
        if identity in self.permit_keys:
            permit = self.permits[self.permit_keys[identity]]
            return dict(granted=permit["state"] in ("reserved", "submitted"),
                        permit_id=permit["permit_id"], reason=permit["state"], replay=True)
        terminal = rec.first_token_s if rec.first_token_s is not None else rec.finish_s
        if (rec.state != "SUBMITTED" or rec.lease_open or terminal is not None
                or any(p['id'] == rid and p['state'] != 'rolled_back' for p in self.permits.values())):
            raise ValueError("request cannot acquire another permit")
        if rec.worker_id == -1:
            rec.worker_id = worker
            self._log("worker_assigned", now_s, id=rid, worker=worker)
        if self.cap is not None and self.held >= self.cap:
            self._log("read_permit_denied", now_s, id=rid, worker=worker,
                      reason="full", held=self.held, cap=self.cap)
            return dict(granted=False, permit_id=None, reason="full")
        before = self.held
        token = uuid.uuid4().hex
        permit = dict(permit_id=token, id=rid, worker=worker, attempt=attempt,
                      acquisition_key=key, state="reserved", granted_s=now_s,
                      registered_s=now_s, forced=False)
        self.permits[token] = permit
        self.permit_keys[identity] = token
        rec.reserved_s, rec.lease_open, rec.lease_release_reason = now_s, True, None
        self._log("admission_reserved", now_s, id=rid, worker=worker, permit_id=token,
                  heavy=True, held_before=before, held_after=self.held, cap=self.cap,
                  theta=self.theta, threshold_version=self.threshold_version,
                  mode=self.c["mode"], reason="normal", placement="scheduler",
                  decision_s=now_s, proof=None, over_cap=self.cap is not None and self.held > self.cap,
                  release_on=self.c["release_on"], held_Bps=0)
        return dict(granted=True, permit_id=token, reason="granted", replay=False)

    def rollback(self, rid, worker, token, now_s):
        permit = self.permits[token]
        if permit["id"] != rid or permit["worker"] != worker:
            raise ValueError("wrong permit owner")
        if permit["state"] == "rolled_back":
            return
        if permit["state"] != "reserved":
            raise ValueError("cannot roll back submitted or released IO")
        rec = self.records[rid]
        before = self.held
        permit["state"], permit["released_s"] = "rolled_back", now_s
        rec.lease_open = False
        rec.lease_release_reason = "allocation_failed"
        self._log("admission_released", now_s, id=rid, permit_id=token,
                  reason="allocation_failed", held_before=before, held_after=self.held)

    def on_event(self, event, now_s):
        if event.event_id in self.seen_events:
            return
        rec = self.records[event.request_id]
        active = [p for p in self.permits.values() if p["id"] == event.request_id
                  and p["state"] in ("reserved", "submitted")]
        super().on_event(event, now_s)
        for permit in active:
            if not rec.lease_open:
                permit.update(state="released", released_s=now_s, release_reason=event.kind)


class FrozenAdmission(FrozenClassification, AdmissionController):
    pass
