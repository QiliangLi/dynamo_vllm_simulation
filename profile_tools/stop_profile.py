"""Stop all workers recorded in a profiling session and identify its captures."""
import argparse
from pathlib import Path
import time

from start_profile import capture_dirs, control, load_run, save


def stop_run(run, data):
    errors = []
    for index, info in data['workers'].items():
        if not info['attempted'] or info['stopped']:
            continue
        try:
            reply = control(info, 'stop_profile', {})
            info['stopped'] = True
            info.pop('stop_error', None)
            print(f'STOP worker{index}: {reply}', flush=True)
        except Exception as exc:
            info['stop_error'] = str(exc)
            errors.append(f'worker{index}: {exc}')
            print(f'STOP_FAILED worker{index}: {exc}', flush=True)
        save(run, data)
    # Directory names may retain the first session's prefix. Attribute by TP PID.
    for index, info in data['workers'].items():
        if not info['attempted'] or not info['stopped'] or info.get('parse_status') == 'complete':
            continue
        for attempt in range(10):
            info['captures'] = capture_dirs(info, set(data['before']))
            info['rank0'] = [p for p in info['captures'] if '_rank0_' in Path(p).name
                             and '_tp0_' in Path(p).name]
            if info['rank0'] or attempt == 9:
                break
            time.sleep(1)
        for path in info['captures']:
            print(f'CAPTURE worker{index}: {path}', flush=True)
        if len(info['rank0']) != 1:
            print(f"CAPTURE_WARNING worker{index}: expected one TP0, found {len(info['rank0'])}", flush=True)
    data['status'] = 'stop_failed' if errors else 'stopped'
    save(run, data)
    print(f'RUN={run}', flush=True)
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, help='Default: latest session started by these scripts')
    args = parser.parse_args()
    run, data = load_run(args.run)
    errors = stop_run(run, data)
    if errors:
        raise SystemExit('\n'.join(errors))
    print('PROFILE_STOPPED; daemon auto-analysis warnings are expected; use analyse_profile.py')


if __name__ == '__main__':
    main()
