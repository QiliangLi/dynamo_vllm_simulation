"""Count stops at the native waiting-loop slot check in the 720 experiment."""
import ast
import inspect
import json
import os
from pathlib import Path
import textwrap

from sim.stack.scheduler_compat import compile_method

_stream = None


def record(size, running, waiting, budget, heavy):
    global _stream
    if _stream is None:
        path = Path(os.environ["SIM_STACK_STEP_LOG"]).with_suffix(".slots.jsonl")
        _stream = path.open("w", buffering=1)
    _stream.write(json.dumps(dict(size=size, running=running, waiting=waiting,
                                  budget=budget, heavy=heavy)) + "\n")


def instrument(tree, pairing):
    check, = (node for node in ast.walk(tree) if isinstance(node, ast.If)
              and ast.unparse(node.test) == "len(self.running) == self.max_num_running_reqs")
    heavy = "prefill_batch.heavy_reads if prefill_batch is not None else 0" if pairing else "None"
    check.body[:0] = ast.parse(f"""
if num_scheduled_tokens:
    from sim.stack.slot_audit import record
    record(len(num_scheduled_tokens), len(self.running), len(self.waiting) + len(self.skipped_waiting), token_budget, {heavy})
""").body


def install_fcfs(scheduler):
    original = scheduler.schedule
    tree = ast.parse(textwrap.dedent(inspect.getsource(original)))
    instrument(tree, False)
    scheduler.schedule = compile_method(tree, original)
