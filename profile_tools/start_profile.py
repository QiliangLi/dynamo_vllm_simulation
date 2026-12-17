"""Record a profiling session and start the selected Dynamo workers."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import urllib.error
import urllib.request
import uuid

DEV = Path(__file__).resolve().parents[1]
LATEST = Path(__file__).resolve().parent / 'latest_run.path'
CAPTURE_NAME = re.compile(r'_(\d+)_(\d{14,})_ascend_pt$')
PROC = Path('/proc')


def save(run, data):
    temporary = run / 'session.json.tmp'
    temporary.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    temporary.replace(run / 'session.json')


def load_run(value=None):
    run = Path(value or LATEST.read_text().strip()).resolve()
    return run, json.loads((run / 'session.json').read_text(encoding='utf-8'))


def process_info(pid):
    proc = PROC / str(pid)
    fields = (proc / 'stat').read_text().rpartition(')')[2].split()
    return int(fields[1]), fields[19]


def descendants(pid):
    parents = {}
    for entry in PROC.iterdir():
        if entry.name.isdecimal():
            try:
                parents[int(entry.name)] = process_info(int(entry.name))[0]
            except OSError:
                pass
    found = {pid}
    while True:
        expanded = found | {child for child, parent in parents.items() if parent in found}
        if expanded == found:
            return sorted(found)
        found = expanded


def worker_info(index, port=None):
    port = port if port is not None else 18200 + index
    matches = []
    for proc in PROC.iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            argv = (proc / 'cmdline').read_bytes().decode().split('\0')
            if not any(argv[i:i + 2] == ['-m', 'dynamo.vllm'] for i in range(len(argv))):
                continue
            env = dict(item.split(b'=', 1) for item in (proc / 'environ').read_bytes().split(b'\0') if b'=' in item)
            if env.get(b'DYN_SYSTEM_PORT') == str(port).encode():
                matches.append((proc, argv))
        except (FileNotFoundError, ProcessLookupError):
            continue
    if len(matches) != 1:
        raise RuntimeError(f'worker{index} port={port}: expected one live dynamo.vllm process, '
                           f'found {[p.name for p, _ in matches]}. Check DYN_SYSTEM_PORT and worker startup.')
    proc, argv = matches[0]
    pid = int(proc.name)
    config = None
    for i, arg in enumerate(argv):
        if arg == '--profiler-config':
            config = json.loads(argv[i + 1])
        elif arg.startswith('--profiler-config='):
            config = json.loads(arg.split('=', 1)[1])
    if not config or not config.get('torch_profiler_dir'):
        raise RuntimeError(f'worker{index}: missing --profiler-config/torch_profiler_dir')
    root = Path(config['torch_profiler_dir'])
    if not root.is_absolute():
        root = (proc / 'cwd').resolve() / root
    return dict(pid=pid, start_ticks=process_info(pid)[1], pids=descendants(pid),
                root=str(root.resolve()), port=port, attempted=False, stopped=False,
                captures=[], rank0=[], parse_status='pending')


def check_previous():
    if not LATEST.is_file():
        return
    run, previous = load_run()
    active = []
    for index, info in previous['workers'].items():
        if not info['attempted'] or info['stopped']:
            continue
        try:
            same_process = process_info(info['pid'])[1] == info['start_ticks']
        except (FileNotFoundError, ProcessLookupError):
            same_process = False
        if same_process:
            active.append(index)
        else:
            info.update(stopped=True, interrupted=True, stop_reason='worker_exited_or_restarted')
            previous['status'] = 'interrupted'
            print(f'PREVIOUS_INTERRUPTED worker{index}: process exited/restarted; raw data retained', flush=True)
    save(run, previous)
    if active:
        raise RuntimeError(f'Previous session still active on workers {active}. Run stop_profile.py first.')


def control(info, action, body):
    # Do not stop a replacement process which happens to reuse the same port.
    if process_info(info['pid'])[1] != info['start_ticks']:
        raise RuntimeError('worker restarted since this profiling session began')
    url = f"http://127.0.0.1:{info['port']}/engine/{action}"
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=60 if action == 'start_profile' else 300) as response:
            text = response.read().decode()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f'{action}: HTTP {exc.code}: {exc.read().decode(errors="replace")}') from exc
    reply = json.loads(text)
    if reply.get('status') != 'ok':
        raise RuntimeError(f'{action}: {reply}')
    return reply


def capture_dirs(info, before):
    result = []
    root = Path(info['root'])
    for path in root.glob('*_ascend_pt'):
        if path.is_symlink() or not path.is_dir() or str(path.resolve()) in before:
            continue
        match = CAPTURE_NAME.search(path.name)
        if match and int(match.group(1)) in info['pids']:
            result.append(str(path.resolve()))
    return sorted(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, nargs='+', choices=(1, 2, 3), default=[1, 2, 3])
    parser.add_argument('--ports', type=int, nargs='+', help='Control ports in --workers order; default 18201/18202/18203')
    parser.add_argument('--output', type=Path, default=DEV / 'profile_results',
                        help='Session logs and parsed results; capture roots come from running worker configs')
    args = parser.parse_args()
    indices = list(dict.fromkeys(args.workers))
    ports = args.ports if args.ports is not None else [18200 + i for i in indices]
    if len(ports) != len(indices):
        parser.error('--ports must have one port per selected worker')
    check_previous()
    workers = {str(i): worker_info(i, port) for i, port in zip(indices, ports)}
    if len({w['port'] for w in workers.values()}) != len(workers):
        raise RuntimeError('Workers share a control port; configure distinct DYN_SYSTEM_PORT values.')
    output = args.output.resolve()
    # Parsed results must not be placed inside a capture which will be cleaned.
    if any(part.endswith('_ascend_pt') for part in output.parts):
        raise ValueError('--output must be outside individual *_ascend_pt capture directories')
    run = output / (datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8])
    run.mkdir(parents=True)
    before = sorted({str(p.resolve()) for w in workers.values()
                     for p in Path(w['root']).glob('*_ascend_pt') if p.is_dir()})
    data = dict(status='starting', before=before, workers=workers)
    save(run, data)
    LATEST.write_text(str(run) + '\n', encoding='utf-8')
    print(f'RUN={run}', flush=True)
    try:
        for index, info in workers.items():
            print(f"WORKER={index} PID={info['pid']} PORT={info['port']} CAPTURE_ROOT={info['root']}", flush=True)
            info['attempted'] = True  # A timeout does not prove that start was rejected.
            save(run, data)
            reply = control(info, 'start_profile', {'profile_prefix': f'trace_worker{index}_{run.name}'})
            print(f'START worker{index}: {reply}', flush=True)
        data['status'] = 'recording'
        save(run, data)
        print('PROFILE_STARTED; run your trace, then execute stop_profile.py', flush=True)
    except BaseException:
        from stop_profile import stop_run
        stop_run(run, data)
        raise


if __name__ == '__main__':
    main()
