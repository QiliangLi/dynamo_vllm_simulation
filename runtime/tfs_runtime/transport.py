"""Dynamo 1.2 runtime construction. Event plane is configured through env."""

import os


def new_runtime(loop, *, client=False):
    from dynamo.runtime import DistributedRuntime

    if client:
        os.environ["DYN_SYSTEM_PORT"] = "-1"
    if os.environ.get("DYN_REQUEST_PLANE_CODEC", "msgpack").lower() != "msgpack":
        raise ValueError("native admission requires msgpack")
    event_plane = os.environ.setdefault("DYN_EVENT_PLANE", "zmq")
    if event_plane != "zmq":
        raise ValueError("this TFS12 transport configuration requires the ZMQ event plane")
    return DistributedRuntime(loop, os.environ.get("DYN_DISCOVERY_BACKEND", "etcd"), "tcp")


def install():
    from sim.stack import dynamo_admission_rpc

    dynamo_admission_rpc.new_runtime = new_runtime
