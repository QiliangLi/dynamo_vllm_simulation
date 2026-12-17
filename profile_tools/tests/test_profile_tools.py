import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import start_profile as start
import stop_profile as stop
import analyse_profile as parse


class ProfileToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.raw = self.root / 'raw'
        self.raw.mkdir()
        self.run = self.root / 'run'
        self.run.mkdir()

    def capture(self, pid=123, rank=0, stamp='20261117023345533'):
        path = self.raw / f'old_prefix_dp0_pp0_tp{rank}_rank{rank}_{pid}_{stamp}_ascend_pt'
        path.mkdir()
        (path / 'FRAMEWORK').mkdir()
        (path / 'FRAMEWORK/raw.bin').write_bytes(b'raw data')
        (path / 'PROF_test').mkdir()
        (path / 'profiler_info_0.json').write_text('{}')
        return path

    def info(self, path):
        return dict(root=str(self.raw), pids=[123, 124], pid=100, start_ticks='10',
                    port=18201, captures=[str(path)], rank0=[str(path)],
                    attempted=True, stopped=True, parse_status='pending')

    def stub_torch(self):
        package = self.root / 'stub/torch_npu/profiler'
        package.mkdir(parents=True)
        (package.parent / '__init__.py').write_text('')
        (package / '__init__.py').write_text('')
        (package / 'profiler.py').write_text('''
import json, os
from pathlib import Path
def analyse(path):
    output = Path(path) / 'ASCEND_PROFILER_OUTPUT'
    output.mkdir(exist_ok=True)
    text = json.dumps({'traceEvents': [{'name': 'test_kernel', 'ph': 'X'}]})
    if os.environ.get('STUB_MODE') == 'invalid':
        text = '{"traceEvents": ['
    (output / 'trace_view.json').write_text(text)
    (output / 'kernel_details.csv').write_text('name,duration\\ntest_kernel,1\\n')
    if os.environ.get('STUB_MODE') == 'error':
        print('Task [CANNTimelineParser] run failed.', flush=True)
''')
        return str(package.parent.parent)

    def test_worker_selection_forms(self):
        for tokens, expected in [(['work', '1'], ['1']), (['work', '1', '3'], ['1', '3']),
                                  (['1 2 3'], ['1', '2', '3']), (['worker2'], ['2']),
                                  (['1,3', '1'], ['1', '3'])]:
            self.assertEqual(parse.select_workers(tokens), expected)
        with self.assertRaises(ValueError):
            parse.select_workers(['4'])

    def fake_worker(self, pid, port=18201):
        proc = self.root / 'proc' / str(pid)
        proc.mkdir(parents=True)
        argv = ['python3', '-m', 'dynamo.vllm', '--profiler-config',
                json.dumps({'torch_profiler_dir': str(self.raw)})]
        (proc / 'cmdline').write_bytes(('\0'.join(argv) + '\0').encode())
        (proc / 'environ').write_bytes(f'DYN_SYSTEM_PORT={port}\0'.encode())
        return proc

    def test_worker_rediscovered_after_restart_without_pid_file(self):
        first = self.fake_worker(100)
        with patch.object(start, 'PROC', self.root / 'proc'), \
             patch.object(start, 'process_info', return_value=(1, '10')), \
             patch.object(start, 'descendants', side_effect=lambda pid: [pid]):
            self.assertEqual(start.worker_info(1)['pid'], 100)
            (first / 'cmdline').unlink()
            self.fake_worker(200)
            self.assertEqual(start.worker_info(1)['pid'], 200)
            self.fake_worker(300, port=19001)
            self.assertEqual(start.worker_info(1, 19001)['pid'], 300)

    def test_missing_or_duplicate_worker_is_not_selected(self):
        self.fake_worker(100, port=18202)
        with patch.object(start, 'PROC', self.root / 'proc'):
            with self.assertRaisesRegex(RuntimeError, 'found \\[\\]'):
                start.worker_info(1)
            self.fake_worker(200, port=18202)
            with self.assertRaisesRegex(RuntimeError, 'expected one live'):
                start.worker_info(2)

    def test_previous_restart_does_not_block_new_capture(self):
        for state in [FileNotFoundError(), (1, '99')]:
            data = dict(status='recording', workers={'1': dict(
                pid=100, start_ticks='10', attempted=True, stopped=False)})
            start.save(self.run, data)
            latest = self.root / 'latest_run.path'
            latest.write_text(str(self.run))
            options = {'side_effect': state} if isinstance(state, Exception) else {'return_value': state}
            with patch.object(start, 'LATEST', latest), patch.object(start, 'process_info', **options):
                start.check_previous()
            saved = json.loads((self.run / 'session.json').read_text())
            self.assertEqual(saved['status'], 'interrupted')
            self.assertTrue(saved['workers']['1']['interrupted'])

    def test_previous_live_capture_requires_stop(self):
        start.save(self.run, dict(status='recording', workers={'1': dict(
            pid=100, start_ticks='10', attempted=True, stopped=False)}))
        latest = self.root / 'latest_run.path'
        latest.write_text(str(self.run))
        with patch.object(start, 'LATEST', latest), \
             patch.object(start, 'process_info', return_value=(1, '10')):
            with self.assertRaisesRegex(RuntimeError, 'still active'):
                start.check_previous()

    def test_pid_mapping_ignores_old_prefix_and_other_worker(self):
        old = self.capture(stamp='20261116000000000')
        current = self.capture()
        rank1 = self.capture(pid=124, rank=1)
        self.capture(pid=456)
        result = start.capture_dirs(self.info(current), {str(old)})
        self.assertEqual(result, sorted([str(current), str(rank1)]))

    def test_stop_attempts_other_workers_after_failure(self):
        current = self.capture()
        data = dict(before=[], workers={'1': self.info(current), '2': self.info(current)})
        for info in data['workers'].values():
            info['stopped'] = False
        with patch.object(stop, 'control', side_effect=[RuntimeError('unavailable'), {'status': 'ok'}]) as ctl:
            errors = stop.stop_run(self.run, data)
        self.assertEqual(ctl.call_count, 2)
        self.assertEqual(len(errors), 1)
        self.assertFalse(data['workers']['1']['stopped'])
        self.assertTrue(data['workers']['2']['stopped'])

    def test_success_archives_then_cleans_only_selected_rank0(self):
        path = self.capture()
        sibling = self.capture(pid=124, rank=1)
        old = self.capture(stamp='20261116000000000')
        data = dict(workers={'1': self.info(path)})
        with patch.dict(os.environ, {'PYTHONPATH': self.stub_torch(), 'STUB_MODE': 'ok'}):
            parse.process_worker(self.run, data, '1')
        self.assertFalse(path.exists())
        self.assertTrue(sibling.exists())
        self.assertTrue(old.exists())
        trace = Path(data['workers']['1']['trace'])
        self.assertTrue(trace.is_file())
        self.assertTrue((trace.parent / 'kernel_details.csv').is_file())
        self.assertEqual(data['workers']['1']['parse_status'], 'complete')
        # Re-running is read-only once successful.
        with patch.object(parse.subprocess, 'Popen', side_effect=AssertionError('unexpected reparse')):
            parse.process_worker(self.run, data, '1')

    def test_failure_logs_or_invalid_json_keep_raw_data(self):
        stub = self.stub_torch()
        for mode, pid in [('error', 123), ('invalid', 125)]:
            with self.subTest(mode=mode):
                path = self.capture(pid=pid)
                data = dict(workers={'1': self.info(path)})
                with patch.dict(os.environ, {'PYTHONPATH': stub, 'STUB_MODE': mode}):
                    with self.assertRaises(RuntimeError):
                        parse.process_worker(self.run, data, '1')
                self.assertTrue((path / 'FRAMEWORK/raw.bin').exists())
                self.assertEqual(data['workers']['1']['parse_status'], 'pending')

    def test_cleanup_refuses_directory_outside_capture_root(self):
        path = self.capture()
        info = self.info(path)
        info['root'] = str(self.root / 'elsewhere')
        with self.assertRaises(RuntimeError):
            parse.raw_path(info)
        self.assertTrue(path.exists())

    def test_http_200_with_error_is_rejected(self):
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return b'{"status":"error","message":"not enabled"}'
        class Opener:
            def open(self, *args, **kwargs): return Reply()
        with patch.object(start, 'process_info', return_value=(1, '10')), \
             patch.object(start.urllib.request, 'build_opener', return_value=Opener()):
            with self.assertRaises(RuntimeError):
                start.control(dict(pid=100, start_ticks='10', port=18201), 'start_profile', {})


if __name__ == '__main__':
    unittest.main()
