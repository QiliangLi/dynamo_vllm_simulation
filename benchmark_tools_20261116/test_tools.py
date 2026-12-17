from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import benchmark as b
import engine as e


class Tokens:
    all_special_ids = [0]
    def get_vocab(self): return {' word' + str(i): i for i in range(1, 101)}
    def decode(self, ids, **kwargs): return ''.join(' word' + str(i) for i in ids)
    def encode(self, s, add_special_tokens=False):
        ids = [int(x) for x in re.findall(r'word(\d+)', s)]
        return ([0] if add_special_tokens else []) + ids


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        with self.server.lock:
            self.server.bodies.append(body)
            if hasattr(self.server, 'force_light_headers'):
                self.server.force_light_headers.append(self.headers.get('X-TFS-Force-Light'))
            if hasattr(self.server, 'policy_headers'):
                self.server.policy_headers.append((self.headers.get('X-TFS-Policy'),
                                                   self.headers.get('X-TFS-Run-Id')))
            count = len(self.server.bodies)
        if count in getattr(self.server, 'fail_at', set()):
            self.send_error(500, 'injected request failure')
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        chunk = dict(id=f'cmpl-test-{count}', choices=[dict(text='' if count % 3 == 0 else 'OK', finish_reason='length')])
        self.wfile.write(('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode())


def fixture(root, name, label='anything', nonce=None, include_c=True):
    tok = root / 'tok'
    tok.mkdir(exist_ok=True)
    (tok / 'tokenizer.json').write_text('{}')
    out = root / name
    out.mkdir()
    catalog = dict(max_model_len=98000, requests=[
        dict(hit_tokens=h, miss_tokens=u, request_class=c, arrival_offset_ms=i * 10,
             block_size=128, max_tokens=1, add_special_tokens=True)
        for i, (h, u, c) in enumerate([(128, 16, 'A'), (256, 32, 'B'), (0, 64, 'C')])])
    if not include_c:
        catalog['requests']=catalog['requests'][:2]
    args = NS(benchmark='pilot24', tokenizer=tok, seed=4, label=label)
    original_read = e.read_json
    def read(path):
        return catalog if Path(path) == b.ROOT / 'catalogs/pilot24.json' else original_read(path)
    with patch.object(e, 'read_json', side_effect=read), redirect_stdout(io.StringIO()):
        if nonce:
            with patch.object(b.uuid, 'uuid4', return_value=NS(hex=nonce)):
                trace = b.build(args, out, Tokens(), list(range(1, 101)))
        else:
            trace = b.build(args, out, Tokens(), list(range(1, 101)))
    return trace


class WorkloadTests(unittest.TestCase):
    def test_a2_workload_shapes(self):
        for case, count, prefixes, last_ms, hit, miss in (
            ('agentx_mooncake_540_50s', 540, 527, 50000, 12809984, 2984132),
            ('mooncake_synthetic_720_30s', 720, 459, 30000, 10291712, 2076788),
            ('mooncake_synthetic_3993_300s', 3993, 1762, 300000, 39092608, 21193515),
        ):
            with self.subTest(case=case):
                catalog = e.read_json(b.ROOT / 'catalogs' / (case + '.json'))
                rows = catalog['requests']
                self.assertNotIn('prepared_trace', catalog)
                self.assertEqual(len(rows), count)
                self.assertEqual(sum(r['hit_tokens'] > 0 for r in rows), prefixes)
                self.assertEqual(rows[-1]['arrival_offset_ms'], last_ms)
                self.assertEqual(sum(r['hit_tokens'] for r in rows), hit)
                self.assertEqual(sum(r['miss_tokens'] for r in rows), miss)
                self.assertTrue(all(r['max_tokens'] == 1 and r['hit_tokens'] % 128 == 0 for r in rows))

    def test_customer_slo_and_p99(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            sample = [(4096, 2000, True), (4097, 10000, True), (8192, 10001, True),
                      (8193, 20000, True), (16385, None, True), (32769, None, False),
                      (51201, 45000, True), (65537, 60000, True), (131073, 100000, True)]
            e.write_json(out / 'run.json', dict(run_id='run_test', trace_id='trace_test',
                         status='complete_with_request_errors', phase='replay', planned_count=len(sample)))
            with (out / 'requests.jsonl').open('w', encoding='utf-8') as stream:
                for tokens, ttft, success in sample:
                    row = dict(expected_prompt_tokens=tokens, success=success, ttft_ms=ttft,
                               e2e_ms=110000, end_ms=110000, send_lateness_ms=5000,
                               usage_length_matches=None, slo_ms=1)
                    row['class'] = 'remote_read'
                    print(e.canonical(row), file=stream)
            result = e.summarize(out)
            totals = result['groups']['ALL']
            self.assertEqual(totals['slo_pass'], 6)
            self.assertEqual(totals['slo_total'], 9)
            self.assertEqual(totals['slo_unknown'], 1)
            self.assertEqual(totals['ttft_ms']['p99'], 100000)
            self.assertEqual([r['slo_limit_ms'] for r in result['slo_by_length']],
                             [2000, 10000, 20000, 30000, 40000, 45000, 60000, 100000])

    def test_prepare_with_catalog_trace_reuses_prompts_and_creates_independent_seeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = fixture(root, 'data')
            tool = root / 'tool'
            (tool / 'catalogs').mkdir(parents=True)
            for name in ('benchmark.py', 'engine.py'):
                shutil.copyfile(b.ROOT / name, tool / name)
            frozen = tool / 'frozen'
            shutil.copytree(trace, frozen)
            e.write_json(tool / 'catalogs/pilot24.json', {'prepared_trace': 'frozen'})
            meta, rows = e.load_trace(frozen)
            expected = [r['preload_prompt'] for r in rows if r['hit_tokens']]
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            server.lock, server.bodies = threading.Lock(), []
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                prepare = [sys.executable, str(tool / 'benchmark.py'), 'prepare',
                           '--benchmark', 'pilot24', '--settle-s', '0',
                           '--endpoint', f'http://127.0.0.1:{server.server_port}/v1/completions',
                           '--tokenizer', str(root / 'missing_tokenizer')]
                run_ids = []
                for i in range(2):
                    out = root / f'prepare{i}'
                    result = subprocess.run(prepare + ['--output', str(out)]
                                            + (['--reindex-od-hits'] if i else []), capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    expected_kv = {'enable_phase2_dump': True}
                    if i:
                        expected_kv['reindex_od_hits'] = True
                    self.assertEqual([body['kv_transfer_params'] for body in server.bodies[-len(expected):]],
                                     [expected_kv] * len(expected))
                    seed = e.read_json(out / 'replay_seed.json')
                    seed_meta, seed_rows = e.load_trace(out / seed['trace'])
                    self.assertEqual(seed['trace_id'], meta['trace_id'])
                    self.assertEqual(seed_rows, rows)
                    self.assertTrue(seed_meta['spec']['reusable_replay'])
                    run_ids.append(e.read_json(out / seed['prepared_run'] / 'run.json')['run_id'])
                self.assertNotEqual(*run_ids)
                self.assertEqual([body['prompt'] for body in server.bodies], expected * 2)
                self.assertEqual(e.load_trace(frozen), (meta, rows))

                (frozen / 'manifest.json').unlink()
                result = subprocess.run(prepare + ['--output', str(root / 'broken')], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b'manifest.json', result.stderr)
                self.assertEqual(len(server.bodies), len(expected) * 2)
                result = subprocess.run(prepare + ['--trace', str(trace), '--output', str(root / 'override')],
                                        capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([body['prompt'] for body in server.bodies], expected * 3)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_prepare_once_replay_twice_with_same_prompts_and_failed_prefix_skips(self):
        for failures in (set(), {1}):
            with self.subTest(failures=failures):
                server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
                server.lock, server.bodies, server.fail_at = threading.Lock(), [], failures
                server.force_light_headers = []
                server.policy_headers = []
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        trace = fixture(root, 'data')
                        for name in ('benchmark.py', 'engine.py', 'install.py'):
                            shutil.copyfile(b.ROOT / name, root / name)
                        install = [sys.executable, str(root / 'install.py')]
                        before_check = (root / 'benchmark.py').read_bytes()
                        subprocess.run(install + ['--check'], check=True, capture_output=True)
                        self.assertEqual((root / 'benchmark.py').read_bytes(), before_check)
                        subprocess.run(install + ['--apply'], check=True, capture_output=True)
                        second = subprocess.run(install + ['--apply'], check=True, capture_output=True)
                        self.assertIn(b'ALREADY_INSTALLED', second.stdout)
                        common = [sys.executable, str(root / 'benchmark.py')]
                        endpoint = ['--endpoint', f'http://127.0.0.1:{server.server_port}/v1/completions']
                        prepare = root / 'prepared'
                        result = subprocess.run(common + ['prepare', '--trace', str(trace),
                            '--output', str(prepare), '--settle-s', '0'] + endpoint, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(len(server.bodies), 2)
                        self.assertEqual(server.policy_headers, [(None, None)] * 2)
                        self.assertTrue(all(x['kv_transfer_params']['enable_phase2_dump'] is True
                                            for x in server.bodies))
                        seed = prepare / 'replay_seed.json'
                        self.assertIn(b'REPLAY_SEED=', result.stdout)
                        # The seed and its files remain usable after moving the entire directory.
                        moved = root / 'moved'
                        prepare.rename(moved)
                        seed = moved / seed.name
                        frozen = (moved / 'trace/manifest.json').read_bytes()
                        run_ids, replays = [], []
                        for i in range(2):
                            before = len(server.bodies)
                            out = root / f'replay{i}'
                            policy = 'tfs'
                            result = subprocess.run(common + ['replay', '--seed', str(seed),
                                '--output', str(out), '--concurrency', '1', '--label', f'group{i}',
                                '--tfs-policy', policy, '--force-light']
                                + (['--prefill-pairing', 'v2.5.0'] if i else []) + endpoint, capture_output=True)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            replays.append(server.bodies[before:])
                            self.assertEqual(server.force_light_headers[before:], ['1'] * len(replays[-1]))
                            self.assertEqual(len(replays[-1]), 3-len(failures))
                            self.assertTrue(all(x['kv_transfer_params']['enable_phase2_dump'] is False
                                                for x in replays[-1]))
                            self.assertTrue(all('reindex_od_hits' not in x['kv_transfer_params']
                                                for x in replays[-1]))
                            summary = e.read_json(out / 'replay/summary.json')
                            self.assertEqual(server.policy_headers[before:],
                                             [(policy, summary['run_id'])] * len(replays[-1]))
                            self.assertEqual(summary['skipped_prepare_failed'], len(failures))
                            run_ids.append(summary['run_id'])
                            self.assertEqual(summary['trace_id'], e.read_json(seed)['trace_id'])
                            self.assertFalse((out / 'prepare').exists())
                        for fcfs, paired in zip(*replays):
                            self.assertEqual(fcfs['kv_transfer_params'], {'enable_phase2_dump': False})
                            self.assertEqual(paired, dict(fcfs, kv_transfer_params=dict(
                                enable_phase2_dump=False, prefill_pairing=True, prefill_pairing_version='v2.5.0')))
                        for option in (['--prefill-pairing'], ['--prefill-pairing', 'other']):
                            invalid = subprocess.run(common + ['replay', '--seed', str(seed),
                                '--force-light', '--tfs-policy', 'tfs'] + option + endpoint, capture_output=True)
                            self.assertEqual(invalid.returncode, 2)
                        self.assertNotEqual(*run_ids)
                        self.assertEqual(frozen, (moved / 'trace/manifest.json').read_bytes())
                        self.assertFalse((moved / 'trace/.replay_claim.json').exists())
                        # Private phase entry cannot write KV into a reusable trace either.
                        config = e.read_json(out / 'replay_config.json')
                        config['body_extra']['kv_transfer_params']['enable_phase2_dump'] = True
                        e.write_json(root / 'unsafe.json', config)
                        before = len(server.bodies)
                        result = subprocess.run(common + ['_phase', '--phase', 'replay',
                            '--trace', str(moved / 'trace'), '--prepared-run', str(moved / 'prepare'),
                            '--config', str(root / 'unsafe.json'), '--output', str(root / 'unsafe')],
                            capture_output=True)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(before, len(server.bodies))
                finally:
                    server.shutdown()
                    thread.join()
                    server.server_close()

    def test_labels_do_not_select_strategy_or_change_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = fixture(root, 'a', 'default', nonce='same')
            c = fixture(root, 'c', 'tfs', nonce='same')
            d = fixture(root, 'd', 'tfs')
            am, ar = e.load_trace(a)
            cm, cr = e.load_trace(c)
            dm, dr = e.load_trace(d)
            self.assertEqual(ar, cr)
            self.assertEqual(am['spec']['workload_id'], dm['spec']['workload_id'])
            self.assertNotEqual(ar[0]['first_block_sha256'], dr[0]['first_block_sha256'])
            for r in ar:
                self.assertEqual(len(e.encode(Tokens(), r['prompt'], True)), r['hit_tokens'] + r['miss_tokens'])

    def test_real_cli_http_prepare_replay_and_duplicate_guard(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.lock = threading.Lock()
        server.bodies = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                trace = fixture(root, 'data')
                out = root / 'sent'
                cmd = [sys.executable, '-u', str(b.ROOT / 'benchmark.py'), 'send', '--trace', str(trace),
                       '--output', str(out), '--endpoint', f'http://127.0.0.1:{server.server_port}/v1/completions',
                       '--label', 'not-a-strategy', '--prepare-concurrency', '2', '--concurrency', '3', '--settle-s', '0']
                result = subprocess.run(cmd, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stdout.decode(errors='replace') + result.stderr.decode(errors='replace'))
                self.assertEqual(len(server.bodies), 5)
                self.assertTrue(all(set(body) == {'model', 'prompt', 'max_tokens', 'temperature', 'stream'} for body in server.bodies))
                summary = e.read_json(out / 'replay/summary.json')['groups']['ALL']
                self.assertEqual(summary['succeeded'], 3)
                self.assertEqual(summary['ttft_unavailable'], 1)
                self.assertEqual(e.read_json(out / 'replay/run.json')['label'], 'not-a-strategy')
                again = subprocess.run(cmd, capture_output=True)
                self.assertNotEqual(again.returncode, 0)
                self.assertEqual(len(server.bodies), 5)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


    def test_phase2_dump_http_payloads_and_saved_config(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.lock = threading.Lock()
        server.bodies = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for option in ('off', 'on'):
                    with self.subTest(option=option):
                        server.bodies.clear()
                        trace = fixture(root, 'data_' + option)
                        out = root / ('sent_' + option)
                        cmd = [sys.executable, str(b.ROOT / 'benchmark.py'), 'send',
                               '--trace', str(trace), '--output', str(out),
                               '--endpoint', f'http://127.0.0.1:{server.server_port}/v1/completions',
                               '--settle-s', '0', '--replay-phase2-dump', option]
                        result = subprocess.run(cmd, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(len(server.bodies), 5)
                        expected = [True, True] + [option == 'on'] * 3
                        self.assertEqual([body['kv_transfer_params']['enable_phase2_dump']
                                          for body in server.bodies], expected)
                        self.assertTrue(all(type(body['kv_transfer_params']['enable_phase2_dump'])
                                            is bool for body in server.bodies))
                        for phase, value in [('prepare', True), ('replay', option == 'on')]:
                            cfg = e.read_json(out / phase / 'run.json')['config']
                            self.assertIs(cfg['body_extra']['kv_transfer_params']['enable_phase2_dump'], value)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_request_failures_skip_only_failed_preparation(self):
        for failures, include_c, expected_requests, skipped, replay_failed in [
                ({4}, True, 5, 0, 1), ({1}, True, 4, 1, 0),
                ({1,2}, True, 3, 2, 0), ({1,2}, False, 2, 2, 0),
                ({1,3}, True, 4, 1, 1)]:
            with self.subTest(failures=failures, include_c=include_c):
                server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
                server.lock = threading.Lock()
                server.bodies = []
                server.fail_at = failures
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        trace = fixture(root, 'data', include_c=include_c)
                        out = root / 'sent'
                        cmd = [sys.executable, str(b.ROOT / 'benchmark.py'), 'send',
                               '--trace', str(trace), '--output', str(out),
                               '--endpoint', f'http://127.0.0.1:{server.server_port}/v1/completions',
                               '--prepare-concurrency', '1', '--concurrency', '1', '--settle-s', '0']
                        result = subprocess.run(cmd, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(len(server.bodies), expected_requests)
                        summary = e.read_json(out / 'replay/summary.json')
                        self.assertEqual(summary['groups']['ALL']['failed'], replay_failed)
                        self.assertEqual(summary['skipped_prepare_failed'], skipped)
                        self.assertEqual(summary['original_planned_count'], 3 if include_c else 2)
                        self.assertEqual(summary['recorded_count'], expected_requests-2)
                        self.assertEqual(summary['groups']['ALL']['succeeded'], expected_requests-2-replay_failed)
                        prep=list(e.jsonl(out/'prepare/requests.jsonl'))
                        replay=list(e.jsonl(out/'replay/requests.jsonl'))
                        skip_rows=list(e.jsonl(out/'replay/skipped_requests.jsonl'))
                        failed_ids={r['request_id'] for r in prep if not r['success']}
                        self.assertEqual({r['request_id'] for r in skip_rows},failed_ids)
                        self.assertFalse(failed_ids & {r['request_id'] for r in replay})
                        _,requests=e.load_trace(trace)
                        offsets={r['request_id']:r['arrival_offset_ms'] for r in requests}
                        for row in replay:
                            self.assertEqual(row['planned_arrival_ms'],offsets[row['request_id']])
                        self.assertEqual(summary['groups']['ALL']['skipped_prepare_failed'],skipped)
                        if not include_c:
                            self.assertEqual(summary['status'],'no_requests_sent')
                            self.assertIsNone(summary['groups']['ALL']['ttft_ms'])
                        elif skipped:
                            self.assertIn('skipped' if not replay_failed else 'skips',summary['status'])
                finally:
                    server.shutdown()
                    thread.join()
                    server.server_close()


if __name__ == '__main__':
    unittest.main()
