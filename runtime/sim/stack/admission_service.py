"""Dynamo 前的请求级准入服务；复用既有 TFS，不访问引擎队列或存储真值。"""
import asyncio
from dataclasses import asdict, replace
import heapq
import json
import os
from pathlib import Path
import re
import time
import uuid

from sim.request_profile import normalize_config
from sim.stack.read_admission import FrozenAdmission
from sim.stack.clock import TimeScale

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32}")


class AdmissionState:
    def __init__(self, config, log_path=None):
        self.config = normalize_config(config)
        if self.config['admission']['release_on'] != 'first_token':
            raise ValueError('process stack requires release_on=first_token; execution feedback RPCs were removed')
        self.clock = TimeScale.from_config(self.config)
        self.controller = FrozenAdmission(dict(self.config["admission"], worker_count=self.config['workers']))
        self.origin = time.monotonic()
        self.aliases = {}
        self.futures = {}
        self.uuid_by_id = {}
        self.tier_pending = {}
        self.tier_snapshots = {}
        self.events = []
        self.delayed = []
        self.sequence = 0
        self.wakeup = asyncio.Event()
        self.fatal = None
        self.rpc_info = None
        self.routing_score = None
        if self.config['routing_accounting']['enabled']:
            from sim.stack.routing_accounting import ScoreClient
            rc = self.config['routing_accounting']
            self.routing_score = ScoreClient(os.environ['SIM_STACK_ROUTING_SCORE_READY'],
                                             rc['waiting_factor'],rc['rpc_timeout_wall_s'])
        self.log = Path(log_path).open("w",buffering=1) if log_path else None

    def now(self):
        return self.clock.to_model(time.monotonic()-self.origin)

    def log_event(self, event, **fields):
        row = dict(t=self.now(),event=event,**fields)
        self.events.append(row)
        if self.log:
            self.log.write(json.dumps(row)+"\n")

    def drain(self):
        for row in self.controller.logs:
            self.events.append(row)
            if self.log:
                self.log.write(json.dumps(row)+"\n")
        self.controller.logs.clear()

    def resolve_tier_profile(self, snapshot):
        from sim.stack.tier_profile import build_tier_profile, enabled, validate_snapshot
        if not enabled(self.config):
            raise ValueError('Dynamo tier profile mode is disabled')
        snapshot = validate_snapshot(snapshot, self.config)
        match = UUID_RE.search(snapshot['request_id'])
        key = uuid.UUID(match.group()).hex if match else None
        rid = self.aliases.get(key)
        if rid is None or rid not in self.tier_pending:
            raise ValueError('unregistered tier-profile request')
        row = self.tier_pending[rid]
        if snapshot['prompt_tokens'] != row['prompt_tokens']:
            raise ValueError('Dynamo and ingress token counts differ')
        if rid in self.tier_snapshots:
            if self.tier_snapshots[rid] != snapshot:
                raise ValueError('tier profile changed after classification; retry/reconciliation is unsupported')
        else:
            profile = build_tier_profile(snapshot, self.config, rid, row['arrival_s'])
            self.controller.on_arrivals([profile], self.now(), force_light=row.get('force_light', False),
                                        experiment=row.get('experiment'))
            self.controller.dispatch_unreserved(rid, self.now())
            self.tier_snapshots[rid] = snapshot
            compute_fields = dict(standalone_compute_s=profile.standalone_compute_s,
                                  compute_time_source=profile.compute_time_source,
                                  hit_tokens=profile.estimated_remote_tokens,
                                  miss_tokens=profile.prompt_tokens - profile.estimated_remote_tokens,
                                  model_sha256=profile.model_sha256)
            self.log_event('dynamo_tier_profile_resolved', id=rid, snapshot=snapshot,
                           estimated_remote_tokens=profile.estimated_remote_tokens,
                           cached_prefix_tokens=min(snapshot['disk_blocks'],
                               (profile.prompt_tokens - 1)//snapshot['block_size'])*snapshot['block_size'],
                           **compute_fields)
            self.drain()
        from sim.stack.storage_hint import attach_http_hint
        body = attach_http_hint({}, self.controller.hints[rid])
        self.log_event('storage_hint_forwarded', id=rid, hint=self.controller.hints[rid],
                       engine_uuid=self.uuid_by_id[rid], source='dynamo_tier')
        hint = self.controller.hints[rid]
        result = dict(annotations=body['nvext']['annotations'], is_heavy_read=hint['is_heavy_read'])
        if 'policy' in hint:
            result.update(policy=hint['policy'], run_id=hint['run_id'])
        return result

    def receive(self, raw, *, transport="unix"):
        raise ValueError('execution feedback RPCs were removed; only admission controls are accepted')

    def control(self, raw, *, transport='unix'):
        """Atomic ledger mutation: no await between checking and debiting."""
        if self.fatal:
            raise RuntimeError(self.fatal)
        if self.config["admission"]["placement"] != "scheduler":
            raise ValueError("scheduler admission is disabled")
        match = UUID_RE.search(raw["request_id"])
        key = uuid.UUID(match.group()).hex if match else None
        if key not in self.aliases:
            raise ValueError("unregistered engine request ID")
        if type(raw["worker_id"]) is not int or not 0 <= raw["worker_id"] < self.config["workers"]:
            raise ValueError("invalid worker ID")
        rid = self.aliases[key]
        self.deliver()
        now = self.now()
        if raw["op"] == 'acquire':
            from sim.stack.storage_hint import validate_hint
            result = self.controller.acquire(rid, raw["worker_id"], raw["acquisition_key"],
                raw["load_attempt_id"], validate_hint(raw["storage_hint"]), now)
            if result['granted'] and self.routing_score is not None:
                reply = self.routing_score.exchange('activate',raw['request_id'],permit_id=result['permit_id'])
                self.log_event('routing_score_activation_queued' if reply.get('queued') else
                               'routing_score_activated',
                               id=rid,permit_id=result['permit_id'],
                               duration_wall_ns=reply['duration_wall_ns'])
        elif raw["op"] == "rollback":
            self.controller.rollback(rid, raw["worker_id"], raw["permit_id"], now)
            if self.routing_score is not None:
                reply = self.routing_score.exchange('rollback',raw['request_id'],permit_id=raw['permit_id'])
                self.log_event('routing_score_rollback_queued' if reply.get('queued') else 'routing_score_rolled_back',id=rid,permit_id=raw['permit_id'],
                               duration_wall_ns=reply['duration_wall_ns'])
            result = dict(released=True)
        elif raw['op'] == 'routing_ready' and self.routing_score is not None:
            record = self.controller.records[rid]
            if (not self.controller.hints[rid]['is_heavy_read'] or record.lease_open
                    or record.worker_id not in (-1,raw['worker_id'])):
                raise ValueError('no-external-load transition conflicts with request ownership or permit')
            reply = self.routing_score.exchange('activate',raw['request_id'],permit_id='no-external-load')
            self.log_event('routing_score_no_external_load_queued' if reply.get('queued') else 'routing_score_no_external_load',id=rid,duration_wall_ns=reply['duration_wall_ns'])
            result = dict(ready=True)
        else:
            raise ValueError("unknown admission operation")
        self.drain()
        return dict(ok=True, **result)

    def queue_event(self, event, engine_id=None, **clock_fields):
        self.sequence += 1
        heapq.heappush(self.delayed,(event.visible_s,self.sequence,event))
        self.log_event("feedback_received",id=event.request_id,kind=event.kind,
                       event_id=event.event_id,worker=event.worker_id,
                       occurred_s=event.occurred_s,visible_s=event.visible_s,
                       payload=event.payload,engine_id=engine_id,**clock_fields)
        self.deliver()
        self.wakeup.set()

    def deliver(self):
        now = self.now()
        while self.delayed and self.delayed[0][0] <= now:
            _,_,event = heapq.heappop(self.delayed)
            event = replace(event, worker_id=self.controller.records[event.request_id].worker_id)
            self.controller.on_event(event,now)
            self.log_event("feedback_delivered",id=event.request_id,kind=event.kind,
                           event_id=event.event_id,occurred_s=event.occurred_s,
                           visible_s=event.visible_s,worker=event.worker_id)
        self.drain()

    def admit(self):
        self.deliver()
        if self.fatal:
            return
        now = self.now()
        if self.config["admission"]["placement"] == "scheduler":
            for rid in sorted(self.controller.pending,
                              key=lambda r: (self.controller.records[r].profile.arrival_s, r)):
                self.controller.dispatch_unreserved(rid, now)
                self.futures[rid].set_result(self.uuid_by_id[rid])
            self.drain()

    async def pump(self):
        while True:
            self.wakeup.clear()
            self.admit()
            now = self.now()
            # Heartbeat and minimum wait are implementation polling intervals
            # in wall seconds. Delayed feedback uses model deadlines.
            targets = [now+self.clock.to_model(0.25)]
            if self.delayed:
                targets.append(self.delayed[0][0])
            try:
                await asyncio.wait_for(self.wakeup.wait(),max(0.001,self.clock.to_wall(min(targets)-now)))
            except asyncio.TimeoutError:
                pass

    def snapshot(self):
        self.deliver()
        return dict(status="failed" if self.fatal else "ready",fatal=self.fatal,
                    execution_feedback='disabled', origin_monotonic_s=self.origin,
                    rpc=self.rpc_info,
                    routing_score=self.routing_score.snapshot() if self.routing_score is not None else None,
                    permits=getattr(self.controller,"permits",{}),
                    storage_hints=getattr(self.controller,"hints",{}),
                    wall_time_scale=self.clock.factor,
                    snapshot=asdict(self.controller.snapshot(self.now())),
                    records={rid:asdict(r) for rid,r in self.controller.records.items()},
                    delayed_events=len(self.delayed),invalid_reasons=sorted(self.controller.invalid_reasons),
                    events=self.events)
