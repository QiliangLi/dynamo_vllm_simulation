"""Install V2.3 on top of the active V2.2.2 release."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import tempfile

HERE = Path(__file__).resolve().parent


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
    old = "choices=('v0', 'v2', 'v2.2.1', 'v2.2.2')"
    new = "choices=('v0', 'v2', 'v2.2.1', 'v2.2.2', 'v2.3')"
    return text if new in text else replace_once(text, old, new)


def patch_versions(text):
    if "self.version in ('v2.2.2', 'v2.3')" in text:
        return text
    text = replace_once(text, "version not in ('v2', 'v2.2.1', 'v2.2.2')",
                        "version not in ('v2', 'v2.2.1', 'v2.2.2', 'v2.3')")
    return replace_once(text, "self.version == 'v2.2.2'", "self.version in ('v2.2.2', 'v2.3')")


def patch_pairing(text):
    if "from .pairing_v23 import V23Batch" in text:
        return text
    anchor = "    from .pairing_versions import VersionedBatch"
    text = replace_once(text, anchor,
                        "    if version == 'v2.3':\n"
                        "        from .pairing_v23 import V23Batch\n"
                        "        return V23Batch(scheduler, running, scheduled_tokens, run)\n"
                        + anchor)
    anchor = "    pair_batch.publish(scheduler_output)"
    text = replace_once(text, anchor,
                        "    if pair_batch.version == 'v2.3':\n"
                        "        pair_batch.finish_aging(num_scheduled_tokens)\n" + anchor)
    anchor = "            **({'stop': self.stop}"
    return replace_once(text, anchor,
                        "            **getattr(self, 'decision_counts', {}),\n" + anchor)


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
    a = p.parse_args()
    if a.rollback:
        restore(json.loads((a.rollback / 'files.json').read_text()))
        print('ROLLBACK_OK; restart workers to reload')
        return
    stack = (a.runtime or active_runtime(a.dev)).resolve() / 'sim/stack'
    print('TFS_STACK=', stack, flush=True)
    if 'from sim.stack.prefill_pairing import inject' not in (stack / 'scheduler_admission.py').read_text():
        raise SystemExit('Install V2.2.2 in the active runtime before applying V2.3.')
    targets = [(a.dev / 'benchmark_tools_20261116/benchmark.py', patch_benchmark),
               (stack / 'pairing_versions.py', patch_versions),
               (stack / 'prefill_pairing.py', patch_pairing)]
    updates = {}
    for path, patch in targets:
        before = path.read_text(encoding='utf-8')
        after = patch(before)
        compile(after, str(path), 'exec')
        if before != after:
            updates[path.resolve()] = after.encode()
    module = stack / 'pairing_v23.py'
    data = (HERE / module.name).read_bytes()
    compile(data, module.name, 'exec')
    if not module.exists() or module.read_bytes() != data:
        updates[module] = data
    print('PLAN', *updates, sep='\n')
    if not updates or a.check:
        print('PREFLIGHT_OK' if a.check else 'ALREADY_INSTALLED')
        return
    backup = Path(tempfile.mkdtemp(prefix='before_pairing_v23_', dir=a.dev / 'temp')).resolve()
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
