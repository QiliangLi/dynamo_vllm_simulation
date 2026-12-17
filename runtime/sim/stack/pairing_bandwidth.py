"""Run-local feedback for four colocated workers, each with two TP ranks."""
from contextlib import contextmanager
from functools import lru_cache
import fcntl
import mmap
import os
from pathlib import Path
import re
import struct

CAPACITY = 25e9
INITIAL_BPS = 18e9
ROOT = Path(os.environ.get('DYN_TFS_FEEDBACK_DIR', '/tmp/pairing_feedback'))
# step, in-flight demand in B/s, TP completion mask, last estimate in B/s
SLOT = struct.Struct('<QdId')


@lru_cache(maxsize=1)
def ledger(run, pid):
    if not re.fullmatch(r'run_[0-9a-f]{32}', run):
        raise ValueError('invalid benchmark run ID for pairing')
    ROOT.mkdir(parents=True, exist_ok=True)
    fd = os.open(ROOT / (run + '.bin'), os.O_RDWR | os.O_CREAT, 0o600)
    file = os.fdopen(fd, 'r+b')
    fcntl.flock(file, fcntl.LOCK_EX)
    try:
        if os.fstat(fd).st_size == 0:
            os.ftruncate(fd, 4 * SLOT.size)
        memory = mmap.mmap(fd, 4 * SLOT.size)
    finally:
        fcntl.flock(file, fcntl.LOCK_UN)
    return file, memory


@contextmanager
def locked(run):
    lock, memory = ledger(run, os.getpid())
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        yield memory
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)


def available(memory, worker):
    others = [SLOT.unpack_from(memory, peer * SLOT.size)[1]
              for peer in range(4) if peer != worker]
    active = [demand for demand in others if demand > 0]
    return max(CAPACITY - sum(active), CAPACITY / (len(active) + 1))


def cached(run, worker):
    with locked(run) as memory:
        return SLOT.unpack_from(memory, worker * SLOT.size)[3] or INITIAL_BPS


def begin(tag, demand):
    run, worker, step = tag
    with locked(run) as memory:
        offset = worker * SLOT.size
        current, active, mask, _ = SLOT.unpack_from(memory, offset)
        if step <= current:
            return
        rate = available(memory, worker)
        if not demand and active:
            SLOT.pack_into(memory, offset, current, active, mask, rate)
        else:
            SLOT.pack_into(memory, offset, step, demand, 0, rate)


def finish_rank(tag, rank, success):
    run, worker, step = tag
    with locked(run) as memory:
        offset = worker * SLOT.size
        current, demand, mask, rate = SLOT.unpack_from(memory, offset)
        if current != step or not demand:
            return
        mask |= 1 << rank
        if not success:
            mask |= 4
        if mask & 3 == 3:
            demand = 0.0
            if not mask & 4:
                rate = available(memory, worker)
        SLOT.pack_into(memory, offset, current, demand, mask, rate)
