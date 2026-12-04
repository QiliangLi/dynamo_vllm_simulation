"""Verify the policy seen by every worker, then compare client metrics."""
import argparse
import json
from pathlib import Path

VERSIONS = ('v2', 'v2.2.1', 'v2.2.2')


def summary(output):
    return json.loads((output / 'replay/summary.json').read_bytes())


def check(output, version):
    s = summary(output)
    run = s['run_id']
    if s['original_planned_count'] != 3993 or s['groups']['ALL']['succeeded'] != 3993:
        raise SystemExit(f'Incomplete replay: inspect {output}/replay/summary.md')
    scheduled_bytes = 0
    for worker in range(4):
        steps = byte_count = 0
        with Path(f'/tmp/tfs_read_{worker}.log').open('rb') as log:
            tag = run.encode()
            for line in log:
                if tag not in line or b'prefill_pairing_step' not in line:
                    continue
                row = json.loads(line)
                if row.get('event') != 'prefill_pairing_step' or row.get('run_id') != run:
                    continue
                if row.get('pairing_version') != version:
                    raise SystemExit(f"worker{worker}: expected {version}, observed {row.get('pairing_version')}")
                steps += 1
                byte_count += row['read_bytes']
        if not steps:
            raise SystemExit(f'worker{worker}: no policy records for {run}')
        scheduled_bytes += byte_count
        print(f'worker{worker}: {version}, steps={steps}, scheduled_remote_GB={byte_count / 1e9:.2f}')
    with (output / 'replay/requests.jsonl').open() as stream:
        planned_bytes = sum(json.loads(line)['expected_hit_tokens'] for line in stream) * 65536
    print(f'KV planned={planned_bytes / 1e9:.2f} GB, '
          f'pairing steps scheduled={scheduled_bytes / 1e9:.2f} GB')


def compare(out):
    print('|策略|成功数|整轮完成 s|四 worker 完成均值 s|平均 TTFT s|P95 TTFT s|P99 TTFT s|平均完成耗时 s|平均发送滞后 ms|')
    print('|---|---:|---:|---:|---:|---:|---:|---:|---:|')
    for version in VERSIONS:
        s = summary(out / version)
        g = s['groups']['ALL']
        worker_ms = s.get('worker_completion', {}).get('mean_worker_finish_ms')
        worker = '—' if worker_ms is None else f'{worker_ms/1000:.3f}'
        def seconds(stats, key):
            return '—' if stats is None else f'{stats[key]/1000:.3f}'
        print(f"|{version}|{g['succeeded']}|{s['finish_from_start_ms']/1000:.3f}|{worker}|"
              f"{seconds(g['ttft_ms'], 'mean')}|{seconds(g['ttft_ms'], 'p95')}|"
              f"{seconds(g['ttft_ms'], 'p99')}|{seconds(g['e2e_ms'], 'mean')}|"
              f"{g['send_lateness_ms']['mean']:.2f}|")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compare', action='store_true')
    parser.add_argument('output', type=Path)
    parser.add_argument('version', choices=VERSIONS, nargs='?')
    args = parser.parse_args()
    if args.compare:
        compare(args.output)
    else:
        check(args.output, args.version)
