# jyf add
import collections
import contextlib
from dataclasses import asdict, dataclass, field
from functools import lru_cache
import json
from multiprocessing import shared_memory
import os
import pickle
from queue import Empty, Queue
import stat
import threading
import time
from typing import TYPE_CHECKING, Any, Iterator, Optional

from vllm.distributed.kv_transfer.kv_connector.v1.base import KVConnectorMetadata
from vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage.task_queue import (
    TaskQueue,
)
from vllm.distributed.parallel_state import get_tp_group

import xxhash
import torch
from vllm.utils.network_utils import make_zmq_socket
import zmq

from vllm.logger import init_logger

if TYPE_CHECKING:
    from rdma import BlockKey

logger = init_logger(__name__)


G_DIM_NUM = 8
G_PAGESIZE = 4 * 1024

G_TRACKER_LOCAL_HOST = "localhost"
G_TRACKER_LOCAL_PORT = 13123

# cross process communication
SHM_NAME = "worker_sync_shm"
PIPE_PATH = "/tmp/worker_scheduler_path"

# best layer rate
G_BEST_LAYER_RATE = 0.8
G_STORAGE_ACCEPTABLE_LENGTH = 128 * 1024
# Descriptor limit for a single XDS packet and for the worker's shared window.
G_BATCH_IO_ACCEPTABLE_LENGTH = 1024


@dataclass
class PdDisaggReqMeta:
    """
    pd disaggregate request meta
    for scheduler worker transmit
    """

    local_block_ids: list[int]
    remote_block_hashes: list[int]
    remote_host: str
    remote_port: int
    remote_engine_id: str
    remote_complete_layer_num: int
    # for mooncake transfer
    transfer_id: str
    remote_bootstrap_addr: str


@dataclass
class PrefixMeta:
    """
    prefix hit request meta
    for scheduler worker transmit
    """

    storage_hit_block_ids: tuple[list[str], list[int]]
    persistent_block_ids: tuple[list[str], list[int]]
    full_block_ids: tuple[list[str], list[int]]
    is_last_chunk: bool


@dataclass
class OdKvStorageConnectorMetadata(KVConnectorMetadata):
    """
    full kv connector metadata
    for scheduler worker transmit
    """

    request_meta: dict[str, PrefixMeta] = field(default_factory=dict)
    pd_disagg_request_meta: dict[str, PdDisaggReqMeta] = field(default_factory=dict)
    scheduler_host: str = ""
    scheduler_port: int = 0


@dataclass
class RequestMeta:
    """
    scheduler side prefix cache request meta
    """

    od_kv_block_hashes: list[str] = field(default_factory=list)
    hbm_hit_block_num: int = 0
    # local_computed_block + external_computed_block
    total_hit_block_num: int = 0
    vllm_block_ids: list[int] = field(default_factory=list)
    token_processed: int = 0
    all_token_ids: list[int] = field(default_factory=list)
    is_pd_prefill: bool = False
    spec_decode_accepted_token_num: int = 0

    @property
    def num_token_ids(self) -> int:
        return len(self.all_token_ids)


@dataclass
class PdDisaggRequest:
    """
    request structure for communication between prefill and decode node
    """

    req_id: list[str]
    transfer_id: list[str]
    layer_id: list[int]

    def to_bytes(self) -> bytes:
        """object -> JSON byte streams"""
        json_str = json.dumps(asdict(self))
        return json_str.encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes):
        """JSON byte streams -> object"""
        json_dict = json.loads(data.decode("utf-8"))
        return cls(**json_dict)


@dataclass
class PdDisaggResponse:
    """
    response structure for communication between prefill and decode node
    """

    req_id: list[str]
    transfer_id: list[str]
    layer_id: list[int]
    store_failed_block_idxs: list[list[int]]

    def to_bytes(self) -> bytes:
        """object -> JSON byte streams"""
        json_str = json.dumps(asdict(self))
        return json_str.encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes):
        """JSON byte streams -> object"""
        json_dict = json.loads(data.decode("utf-8"))
        return cls(**json_dict)


@dataclass
class PdDisaggSchedulerReqResource:
    """
    pd disaggrate request scheduler side resource structure
    """

    local_complete_layer_num: int
    remote_complete_layer_num: int
    remote_host: str
    remote_port: str
    block_ids: list[int]
    block_hashes: list[int]
    remote_engine_id: int
    create_time: int
    executed: bool

    # for mooncake transfer
    transfer_id: str
    remote_bootstrap_addr: str


class PdDisaggSchedulerResourceTracker:
    """
    pd disaggrate request scheduler side resource tracker
    """

    def __init__(self):
        self.send_request_resources: dict[str, PdDisaggSchedulerReqResource] = {}
        self.recv_request_resources: dict[str, PdDisaggSchedulerReqResource] = {}
        self.pd_listen_host: str = "localhost"
        self.pd_listen_port: int = 0


@dataclass
class PdDisaggWorkerReqResource:
    block_ids: torch.Tensor
    block_hashes: torch.Tensor
    local_complete_layer_num: int
    remote_complete_layer_num: int
    layer_failed_block_idx: list[list[int]]
    reported: int

    # for mooncake transfer
    transfer_id: str
    remote_bootstrap_addr: str


class PdDisaggWorkerResourceTracker:
    def __init__(self, device_type):
        self.device_type = device_type

        self.request_resources: dict[str, PdDisaggWorkerReqResource] = {}

        self.task_queue = TaskQueue()
        self.task_queue.start_worker()

        self.tp_group = get_tp_group()

        self.done_recving_count = collections.defaultdict(int)

        self.pd_listen_host: str = "localhost"
        self.pd_listen_port: int = 0


@dataclass
class WorkerBatchIoMetadata:
    batch_io_name: str
    io_num: int
    layer_idx: int
    mr_id_list: list[int]
    block_hash_list: list[int]
    hbm_addr_list: list[int]
    storage_offset_list: list[int]
    length_list: list[int]
    block_id_list: list[int]
    io_id: int
    block_key_list: list["BlockKey"] | None = None


class EventPool:
    def __init__(self, max_size, num_layers, is_prefill=False):
        self.max_size = max_size
        self.free_events = Queue()
        self.is_prefill = is_prefill
        if is_prefill:
            self.layer_events = [get_module().Event() for _ in range(num_layers)]
            for _event in self.layer_events:
                _event.record()
        for _ in range(num_layers):
            _event = get_module().Event()
            _event.record()
            self.free_events.put(_event)
        self._lock = threading.Lock()
        logger.debug(
            f"EventPool create {self.free_events.qsize()} event, max_size: {max_size}, num_layers:{num_layers}"
        )

    def acquire(self):
        try:
            return self.free_events.get_nowait()
        except Empty:
            logger.warning(f"Pool empty, creating new event for acquire!")
            return get_module().Event()

    def acquire_layer_event(self, layer_id):
        assert self.is_prefill, "Only support acquire_layer_event in prefill mode"
        return self.layer_events[layer_id]

    def acquire_many(self, count):
        events = []
        for _ in range(count):
            try:
                events.append(self.free_events.get_nowait())
            except Empty:
                events.append(get_module().Event())
        return events

    def release(self, event, need_sync, need_recycle):
        if need_sync:
            try:
                # if not event.query():
                event.synchronize()  # 必须要sync等数据读/写完成
            except Exception as e:
                logger.error(f"event synchronize failed, err: {e}")
        if need_recycle:
            if self.free_events.qsize() < self.max_size:
                self.free_events.put_nowait(event)
            else:
                del event

    def clean(self):
        while not self.free_events.empty():
            self.free_events.get()


class RequestHasher:
    """hash(xxhash) request to generate storage block id"""

    _SEED_HASH = None

    def __init__(self, vllm_config, rank_id):
        meta = f"{vllm_config.model_config.model}:{vllm_config.parallel_config.world_size}:{vllm_config.model_config.dtype}:{rank_id}"
        self.meta_bytes = meta.encode("utf-8")

        if RequestHasher._SEED_HASH is None:
            RequestHasher._SEED_HASH = self("NDS_HASH_SEED")

    def __call__(self, input_data) -> int:
        if isinstance(input_data, str):
            input_bytes = input_data.encode("utf-8")
        else:
            input_bytes = pickle.dumps(input_data, protocol=pickle.HIGHEST_PROTOCOL)

        # h = hashlib.md5(self.meta_bytes + input_bytes)
        # return int.from_bytes(h.digest()[-7:], byteorder="big")
        h = xxhash.xxh3_128_intdigest(input_bytes, seed=1337)
        # h_int64 = np.array(h, dtype=np.uint64).view(np.int64).item()
        # h_int64 = h if h <= 0x7FFFFFFFFFFFFFFF else h - 0x10000000000000000
        return h


def align_to_block_size(num_tokens: int, block_size) -> int:
    """Align the number of tokens to the block size."""
    return (num_tokens - 1) // block_size * block_size


def get_shared_mem_resources(shm_name, shm_size, engine_id):
    """
    create shared memory
    """
    # 1. initialize
    try:
        shm = shared_memory.SharedMemory(
            name=shm_name + engine_id, create=True, size=shm_size
        )
        shm.buf[:shm_size] = b"\x00" * shm_size  # creator clean the memory
    except FileExistsError:
        # sleep for a while to wait shm created
        time.sleep(5)
        shm = shared_memory.SharedMemory(name=shm_name + engine_id)

    int64_view = shm.buf.cast("q")
    return shm, int64_view


def get_event_pipe(pipe_path):
    """
    safely create pipe and avoid racing
    """
    try:
        # try create pipe
        os.mkfifo(pipe_path, mode=0o666)
        print(f"[*] pip {pipe_path} successfully created")
    except FileExistsError:
        # if exist, then check if it's a real pipe
        if not stat.S_ISFIFO(os.stat(pipe_path).st_mode):
            raise RuntimeError(f"path {pipe_path} exists and is not a FIFO pipe")
        print(f"[*] pipe {pipe_path} exists，just use it")

    return pipe_path


@contextlib.contextmanager
def zmq_ctx(socket_type: Any, addr: str) -> Iterator[zmq.Socket]:
    """Context manager for a ZMQ socket"""

    if socket_type not in (zmq.ROUTER, zmq.REQ, zmq.PUSH, zmq.DEALER):
        raise ValueError(f"Unexpected socket type: {socket_type}")

    ctx: Optional[zmq.Context] = None
    try:
        ctx = zmq.Context()  # type: ignore[attr-defined]
        yield make_zmq_socket(
            ctx=ctx, path=addr, socket_type=socket_type, bind=socket_type == zmq.ROUTER
        )
    finally:
        if ctx is not None:
            ctx.destroy(linger=5000)


@lru_cache(maxsize=1)
def get_module():
    return torch.get_device_module()


def get_stream_id(stream):
    return stream._as_parameter_.value


def extract_layer_index(layer_name: str) -> int:
    """
    Copied from vllm.model_executor.models.utils as import cause cycle dependence
    Extract the layer index from the module name.
    Examples:
    - "encoder.layers.0" -> 0
    - "encoder.layers.1.self_attn" -> 1
    - "2.self_attn" -> 2
    - "model.encoder.layers.0.sub.1" -> ValueError
    """
    subnames = layer_name.split(".")
    int_vals: list[int] = []
    for subname in subnames:
        try:
            int_vals.append(int(subname))
        except ValueError:
            continue
    assert len(int_vals) == 1, (
        f"layer name {layer_name} should only contain one integer"
    )
    return int_vals[0]
