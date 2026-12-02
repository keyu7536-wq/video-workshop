"""Cancellation must report a real signal and never poison a subsequent run."""
import os
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import paper_video as pv
import studio_server as server
from studio_process import process_alive
from tests.test_backend_robustness import HTTPFixture


class CancellationTests(unittest.TestCase):
    def manager(self):
        manager = server.Manager()
        manager.process = Mock(pid=12345)
        manager.process.poll.return_value = None
        return manager

    @unittest.skipUnless(os.name == 'nt', 'Windows cancellation command boundary')
    def test_failed_stop_does_not_mark_the_running_task_cancelled(self):
        manager = self.manager()
        with patch.object(server.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'denied')):
            with self.assertRaisesRegex(RuntimeError, '停止'):
                manager.cancel()
        self.assertFalse(manager.cancelled)
        self.assertTrue(manager.snapshot()['active'])

    @unittest.skipUnless(os.name == 'nt', 'Windows cancellation command boundary')
    def test_cancel_timeout_has_a_bounded_wait_and_retains_running_status(self):
        manager = self.manager()
        def timeout(*args, **kwargs):
            self.assertEqual(kwargs.get('timeout'), 10)
            raise subprocess.TimeoutExpired(args[0], 10)
        with patch.object(server.subprocess, 'run', side_effect=timeout):
            with self.assertRaisesRegex(RuntimeError, '停止'):
                manager.cancel()
        self.assertFalse(manager.cancelled)

    @unittest.skipUnless(os.name == 'nt', 'Windows cancellation command boundary')
    def test_natural_exit_during_stop_failure_is_not_relabelled_cancelled(self):
        manager = self.manager()
        manager.process.poll.side_effect = [None, 0]
        with patch.object(server.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)):
            self.assertFalse(manager.cancel())
        self.assertFalse(manager.cancelled)

    @unittest.skipUnless(os.name == 'nt', 'Windows cancellation command boundary')
    def test_cancel_holds_run_ownership_until_the_signal_result(self):
        manager = self.manager()
        observed = []
        def send_signal(*args, **kwargs):
            def competitor():
                acquired = manager.lock.acquire(blocking=False)
                observed.append(acquired)
                if acquired: manager.lock.release()
            thread = threading.Thread(target=competitor)
            thread.start(); thread.join(2)
            return subprocess.CompletedProcess([], 0)
        with patch.object(server.subprocess, 'run', side_effect=send_signal):
            requested = manager.cancel()
        self.assertEqual(observed, [False])
        self.assertTrue(requested)
        self.assertTrue(manager.cancelled)

    def test_idle_stop_is_a_noop(self):
        manager = server.Manager()
        with patch.object(server.subprocess, 'run') as command:
            self.assertFalse(manager.cancel())
        command.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Real Windows worker subtree cleanup')
    def test_actual_cancel_ends_owned_worker_subtree_and_can_run_again(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); job = root / 'jobs' / 'owned-fixture'
            (job / 'analysis').mkdir(parents=True)
            pv.save_json(job / 'job.json', {'status': 'prepared', 'engine': 'studio'})
            script = root / 'studio_engine.py'
            script.write_text(
                'import subprocess,sys,time\nfrom pathlib import Path\n'
                'job=Path(sys.argv[2])\n'
                'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"])\n'
                '(job/"child-pid.txt").write_text(str(child.pid))\n'
                'print("owned fixture ready",flush=True)\ntime.sleep(30)\n', encoding='utf-8')
            manager = server.Manager()
            with patch.object(server, 'ROOT', root):
                manager.start(job, 'render')
                try:
                    deadline = time.monotonic() + 5
                    while not (job / 'child-pid.txt').is_file() and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertTrue((job / 'child-pid.txt').is_file())
                    child_pid = int((job / 'child-pid.txt').read_text())
                    self.assertTrue(manager.cancel())
                    manager.worker.join(10)
                    self.assertFalse(manager.snapshot()['active'])
                    self.assertIs(process_alive(child_pid), False)
                    self.assertEqual(pv.load_json(job / 'job.json')['status'], 'cancelled')
                    script.write_text('import json,sys\nfrom pathlib import Path\n'
                        'p=Path(sys.argv[2])/"job.json"\ns=json.loads(p.read_text())\n'
                        's["status"]="prepared"\np.write_text(json.dumps(s))\n', encoding='utf-8')
                    manager.start(job, 'prepare')
                    manager.worker.join(10)
                    self.assertFalse(manager.snapshot()['active'])
                    self.assertEqual(pv.load_json(job / 'job.json')['status'], 'prepared')
                finally:
                    if manager.process and manager.process.poll() is None:
                        manager.cancel()
                        manager.worker.join(10)


class CancellationHTTPTests(HTTPFixture):
    def request_cancel(self):
        request = Request(f'http://127.0.0.1:{self.http.server_port}/api/cancel',
            data=b'{}', headers={'Content-Type': 'application/json'})
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def test_pending_collector_does_not_report_already_stopped(self):
        with patch.object(self.http.manager, 'cancel', return_value=True), \
             patch.object(self.http.manager, 'snapshot', return_value={'active': True}):
            result = self.request_cancel()
        self.assertEqual(result, {'requested': True, 'active': True, 'stopped': False})

    def test_stop_failure_is_an_error_response(self):
        with patch.object(self.http.manager, 'cancel', side_effect=RuntimeError('停止失败，任务仍在运行')):
            with self.assertRaises(HTTPError) as raised:
                self.request_cancel()
        self.assertEqual(raised.exception.code, 400)
        self.assertIn('停止失败', json.load(raised.exception)['error'])


if __name__ == '__main__':
    unittest.main()
