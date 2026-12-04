"""Install the small pairing delta into the active four-worker release."""
import argparse
import ast
import json
import os
from pathlib import Path
import shlex
import shutil
import tempfile

HERE = Path(__file__).resolve().parent
OD_REL = 'vllm/distributed/kv_transfer/kv_connector/v1/od_kv_storage'
MODULES = ('minimax_prefill_batch.py', 'prefill_pairing.py', 'pairing_bandwidth.py',
           'pairing_versions.py')


def launcher_runtime(dev):
    roots = set()
    for worker in range(4):
        launcher = dev / f'{worker}.run_vllm_single_minimax_m2.5.bash'
        bindings = [line.partition('=')[2] for line in launcher.read_text().splitlines()
                    if line.startswith('export DYN_FRONTEND_RUNTIME_DIR=')]
        if not bindings:
            raise SystemExit(f'No release binding in {launcher}. Pass --runtime <active source/tfs-runtime>.')
        stage = Path(shlex.split(bindings[-1])[0])
        root = stage.parent / 'source/tfs-runtime'
        if not (stage.is_absolute() and stage.name == 'stage'
                and (root / 'sim/stack/scheduler_admission.py').is_file()):
            raise SystemExit(f'Invalid TFS release binding in {launcher}: {stage}')
        roots.add(root.resolve())
    if len(roots) != 1:
        raise SystemExit(f'Worker launcher releases differ: {roots}')
    return roots.pop()


def active_runtime(dev):
    roots = set()
    for pidfile in Path('/tmp/dynamo-pids').glob('worker*.pid'):
        proc = Path('/proc') / pidfile.read_text().strip()
        if not (proc / 'environ').exists():
            continue
        env = dict(x.split(b'=', 1) for x in (proc / 'environ').read_bytes().split(b'\0') if b'=' in x)
        if b'DYN_TFS_WORKER_INDEX' not in env:
            continue
        for entry in os.fsdecode(env.get(b'PYTHONPATH', b'')).split(':'):
            path = Path(entry)
            if path.is_absolute() and (path / 'sim/stack/scheduler_admission.py').is_file():
                roots.add(path.resolve())
                break
    if not roots:
        return launcher_runtime(dev)
    if len(roots) != 1:
        raise SystemExit(f'Cannot identify one active TFS runtime: {roots}. Pass --runtime <active source/tfs-runtime>.')
    return roots.pop()


def replace_once(text, anchor, replacement):
    if text.count(anchor) != 1:
        raise ValueError(f'Expected one source anchor: {anchor!r}')
    return text.replace(anchor, replacement)


def patch_benchmark(text):
    if "choices=('v0', 'v2', 'v2.2.1', 'v2.2.2')" in text and "['prefill_pairing_version']" in text:
        return text
    flag = "            q.add_argument('--prefill-pairing', action='store_true')"
    setting = "            replay_extra['kv_transfer_params']['prefill_pairing'] = True"
    if flag not in text:
        anchor = "            q.add_argument('--tfs-policy'"
        text = replace_once(text, anchor, flag + "\n" + anchor)
        lines = text.splitlines(True)
        pos, = [i for i, line in enumerate(lines) if 'replay_extra =' in line and 'enable_phase2_dump' in line]
        lines.insert(pos + 1, """        if a.command == 'replay' and a.prefill_pairing:
            if not a.force_light or a.tfs_policy != 'tfs':
                raise ValueError('Pairing comparison needs --force-light --tfs-policy tfs')
            replay_extra['kv_transfer_params']['prefill_pairing'] = True
""")
        text = ''.join(lines)
    # The old bare flag still sends a boolean. A named version rides in the same payload.
    text = replace_once(text, flag, "            q.add_argument('--prefill-pairing', nargs='?', "
                        "const='v0', choices=('v0', 'v2', 'v2.2.1', 'v2.2.2'))")
    return replace_once(text, setting, setting + "\n            if a.prefill_pairing != 'v0':\n"
                        "                replay_extra['kv_transfer_params']['prefill_pairing_version'] = a.prefill_pairing")


def patch_gate(text):
    if 'from sim.stack.prefill_pairing import inject' in text:
        return text
    anchor = '    ast.fix_missing_locations(tree)'
    return replace_once(text, anchor, '    from sim.stack.prefill_pairing import inject\n'
                        '    inject(tree, loop)\n' + anchor)


def patch_common(text):
    if 'pairing_tag:' in text:
        return text
    anchor = '    layer_submit_batch_size: int = 0'
    return replace_once(text, anchor, anchor + '\n    pairing_tag: tuple | None = None')


def patch_od(text):
    if 'from sim.stack.pairing_bandwidth import finish_rank' in text:
        return text
    tree = ast.parse(text)
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    start, wait = funcs['start_load_kv'], funcs['wait_for_layer_load']
    body = text.splitlines(True)
    assign, = [n for n in ast.walk(wait) if isinstance(n, ast.Assign)
               and isinstance(n.value, ast.Call) and ast.unparse(n.value.func).endswith('.xds_wait')]
    loop, = [n for n in wait.body if isinstance(n, ast.For) and assign in ast.walk(n)]
    first = start.body[1] if ast.get_docstring(start) else start.body[0]
    edits = [(first.lineno - 1, first.col_offset, '''self._pairing_tag = getattr(connector_metadata, 'pairing_tag', None)
self._pairing_read_ok = True'''),
             (assign.end_lineno, assign.col_offset, '''if self._pairing_tag and (ret != 0 or any(result_list)):
    self._pairing_read_ok = False'''),
             (loop.end_lineno, loop.col_offset, '''if self._pairing_tag and layer_idx == self._end_layer - 1:
    from sim.stack.pairing_bandwidth import finish_rank
    finish_rank(self._pairing_tag, self._tp_rank, self._pairing_read_ok)
    self._pairing_tag = None''')]
    for index, indent, code in sorted(edits, reverse=True):
        body[index:index] = [' ' * indent + line + '\n' for line in code.splitlines()]
    return ''.join(body)


def put(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        tmp.chmod(path.stat().st_mode & 0o7777 if path.exists() else 0o644)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def restore(records):
    for name, backup in reversed(records):
        path = Path(name)
        if backup is None:
            path.unlink(missing_ok=True)
        else:
            put(path, Path(backup).read_bytes())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--rollback', metavar='BACKUP_DIR', type=Path)
    p.add_argument('--dev', type=Path, default=Path.cwd())
    p.add_argument('--runtime', type=Path)
    p.add_argument('--od', type=Path, default=Path('/vllm-workspace/vllm') / OD_REL)
    a = p.parse_args()
    if a.rollback:
        restore(json.loads((a.rollback / 'files.json').read_text()))
        print('ROLLBACK_OK; restart workers to reload')
        return
    stack = (a.runtime or active_runtime(a.dev)).resolve() / 'sim/stack'
    print('TFS_STACK=', stack, 'OD=', a.od.resolve(), flush=True)
    targets = [(a.dev / 'benchmark_tools_20261116/benchmark.py', patch_benchmark),
               (stack / 'scheduler_admission.py', patch_gate),
               (a.od / 'common.py', patch_common), (a.od / 'worker.py', patch_od)]
    updates = {}
    for path, patch in targets:
        path = path.resolve()
        before = path.read_text(encoding='utf-8')
        after = patch(before)
        compile(after, str(path), 'exec')
        if before != after:
            updates[path] = after.encode()
    for name in MODULES:
        data = (HERE / name).read_bytes()
        compile(data, name, 'exec')
        dest = stack / name
        if not dest.exists() or dest.read_bytes() != data:
            updates[dest] = data
    print('PLAN', *updates, sep='\n')
    if not updates or a.check:
        print('PREFLIGHT_OK' if a.check else 'ALREADY_INSTALLED')
        return
    backup = Path(tempfile.mkdtemp(prefix='before_pairing275_', dir=a.dev / 'temp')).resolve()
    records = []
    for index, path in enumerate(updates):
        saved = None
        if path.exists():
            saved = str(backup / str(index))
            shutil.copy2(path, saved)
        records.append([str(path), saved])
    (backup / 'files.json').write_text(json.dumps(records, indent=2))
    try:
        for path, data in updates.items():
            put(path, data)
    except BaseException:
        restore(records)
        raise
    print(f'INSTALL_OK BACKUP={backup}')


if __name__ == '__main__':
    main()
