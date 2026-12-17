"""Parse selected workers' rank0, archive results, then remove successful raw captures."""
import argparse
import faulthandler
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from start_profile import load_run, save

FAILURE = re.compile(r'Task\s+\[.*?\]\s+run failed|Traceback \(most recent call last\)|'
                     r'No space left on device|Failed to export CANN', re.I)


def validate_trace(path):
    with path.open(encoding='utf-8') as stream:
        data = json.load(stream)
    events = data.get('traceEvents', []) if isinstance(data, dict) else data
    if not isinstance(events, list) or not events:
        raise RuntimeError(f'Empty timeline: {path}')
    print(f'TRACE_EVENTS={len(events)}', flush=True)


def analyse_child(path):
    from torch_npu.profiler.profiler import analyse
    faulthandler.enable()
    faulthandler.dump_traceback_later(60, repeat=True)
    start = time.perf_counter()
    try:
        analyse(str(path))
    finally:
        faulthandler.cancel_dump_traceback_later()
    validate_trace(path / 'ASCEND_PROFILER_OUTPUT/trace_view.json')
    print(f'ANALYSE_SECONDS={time.perf_counter() - start:.2f}', flush=True)


def select_workers(tokens):
    result = []
    for token in tokens:
        for part in re.split(r'[\s,]+', token.strip().lower()):
            if part in ('', 'work', 'worker'):
                continue
            part = re.sub(r'^(?:worker|work)', '', part)
            if part not in ('1', '2', '3'):
                raise ValueError(f'Invalid worker: {token}; use 1, 2, 3 or combinations')
            if part not in result:
                result.append(part)
    if not result:
        raise ValueError('Specify workers, e.g. work 1 2 3')
    return result


def raw_path(info):
    if len(info['rank0']) != 1:
        raise RuntimeError(f"Expected one rank0 capture, found: {info['rank0']}")
    source = Path(info['rank0'][0])
    root = Path(info['root']).resolve()
    if source.is_symlink() or source.resolve().parent != root or not source.name.endswith('_ascend_pt'):
        raise RuntimeError(f'Refusing cleanup outside recorded capture root: {source}')
    if str(source) not in info['captures']:
        raise RuntimeError('Capture is not recorded in this session')
    return source


def archive_and_clean(run, index, info, source):
    destination = run / 'parsed' / f'worker{index}' / source.name
    destination.mkdir(parents=True, exist_ok=True)
    output = source / 'ASCEND_PROFILER_OUTPUT'
    target = destination / 'ASCEND_PROFILER_OUTPUT'
    # Same-filesystem moves do not duplicate large trace data. If interrupted
    # after the move, the saved parsed output can be validated on the next run.
    if output.exists():
        if target.exists():
            raise RuntimeError(f'Both source and archived output exist; inspect {destination}')
        shutil.move(str(output), str(target))
    trace = target / 'trace_view.json'
    validate_trace(trace)
    for path in source.glob('profiler*.json'):
        shutil.copy2(path, destination / path.name)
    if (source / 'logs').is_dir():
        shutil.copytree(source / 'logs', destination / 'logs', dirs_exist_ok=True)
    info['trace'] = str(trace)
    info['parse_status'] = 'archived'
    # Caller persists the archive location before destructive cleanup.
    return trace


def process_worker(run, data, index):
    info = data['workers'][index]
    if not info['stopped']:
        raise RuntimeError(f'worker{index} has not confirmed stop; run stop_profile.py')
    source = raw_path(info)
    if info.get('parse_status') == 'complete':
        validate_trace(Path(info['trace']))
        print(f"TRACE_VIEW worker{index}={info['trace']}", flush=True)
        return
    log = run / f'worker{index}_analyse.log'
    archived = run / 'parsed' / f'worker{index}' / source.name / 'ASCEND_PROFILER_OUTPUT'
    if not archived.exists():
        print(f'ANALYSE worker{index}: {source}', flush=True)
        bad = False
        with log.open('w', encoding='utf-8') as saved:
            child = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve()),
                                      '--_analyse', str(source)], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
            try:
                for line in child.stdout:
                    print(line, end='', flush=True)
                    saved.write(line)
                    saved.flush()
                    bad |= bool(FAILURE.search(line))
                code = child.wait()
            except BaseException:
                child.terminate()
                child.wait()
                raise
            finally:
                child.stdout.close()
        if code or bad:
            raise RuntimeError(f'Parsing failed; raw data retained. Inspect {log}')
    trace = archive_and_clean(run, index, info, source)
    save(run, data)
    # Delete only this worker's parsed rank0 source. Rank1 and other runs stay.
    source = raw_path(info)
    if source.exists():
        if trace.resolve().is_relative_to(source.resolve()):
            raise RuntimeError('Parsed results must be outside the raw capture before cleanup')
        shutil.rmtree(source)
    info['parse_status'] = 'complete'
    info.pop('parse_error', None)
    save(run, data)
    print(f'RAW_REMOVED worker{index}={source}', flush=True)
    print(f'TRACE_VIEW worker{index}={trace}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workers', nargs='*', help='work 1, work 1 2 3, "1 3", or worker2')
    parser.add_argument('--run', type=Path, help='Default: latest session started by these scripts')
    parser.add_argument('--_analyse', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args._analyse:
        analyse_child(args._analyse)
        return
    indices = select_workers(args.workers)
    run, data = load_run(args.run)
    for index in indices:
        if index not in data['workers']:
            raise ValueError(f'worker{index} was not selected for this session')
    failed = []
    for index in indices:
        try:
            process_worker(run, data, index)
        except Exception as exc:
            data['workers'][index]['parse_error'] = str(exc)
            save(run, data)
            failed.append(index)
            print(f'FAILED worker{index}: {exc}', flush=True)
    print(f'RUN={run}', flush=True)
    if failed:
        raise SystemExit('Failed workers: ' + ', '.join(failed) + '; their raw data was not deleted.')
    print('SELECTED_WORKERS_PARSED; rank1 captures retained', flush=True)


if __name__ == '__main__':
    main()
