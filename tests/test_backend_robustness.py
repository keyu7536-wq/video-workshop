"""Regression checks for deliberate editor changes and malformed boundary data."""
import copy
import json
import socket
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import paper_video as pv
import studio_engine as engine
import studio_server as server
from studio_plan_repair import repair_plan_once


ORIGINAL = '原来由模型生成的讲稿。'
EDITED = '我在编辑器亲自改好的讲稿。'


def draft(text=ORIGINAL):
    value = {'title': '编辑测试', 'summary': '测试', 'source_issues': [], 'unused_sources': [],
             'blocks': [{'id': 'b1', 'chapter': '过程', 'narration': text, 'evidence': [],
                         'shots': [{'kind': 'card', 'source_id': '', 'in': 0, 'duration': 4,
                                    'bbox': [], 'label': '过程', 'card_text': '测试', 'cue': ''}]}]}
    engine.validate(value, [])
    return value


class HTTPFixture(unittest.TestCase):
    def setUp(self):
        self.resources = []
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root / 'jobs' / 'editable'
        (self.job / 'analysis').mkdir(parents=True)
        self.original = draft()
        pv.save_json(self.job / 'job.json', {'engine': 'studio', 'status': 'prepared'})
        pv.save_json(self.job / 'request.json', {'script': '', 'auto_repair': True})
        pv.save_json(self.job / 'analysis/studio_plan.json', self.original)
        pv.save_json(self.job / 'analysis/sources.json', [])
        root_patch = patch.object(server, 'ROOT', self.root)
        root_patch.start(); self.addCleanup(root_patch.stop)
        inbox_patch = patch.object(server, 'INBOX', self.root / 'uploads')
        inbox_patch.start(); self.addCleanup(inbox_patch.stop)
        self.http = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        self.http.manager = server.Manager()
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def save(self, plan):
        request = Request(f'http://127.0.0.1:{self.http.server_port}/api/plan',
            data=json.dumps({'job_id': self.job.name, 'plan': plan}).encode(),
            headers={'Content-Type': 'application/json'})
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            return json.load(response)


class EditorialProtectionTests(HTTPFixture):
    def test_user_edit_of_generated_narration_becomes_protected_input(self):
        response = self.save(draft(EDITED))
        self.assertEqual(response['script'], EDITED)
        self.assertEqual(pv.load_json(self.job / 'request.json')['script'], EDITED)

    def test_visual_only_save_does_not_lock_untouched_generated_narration(self):
        edited = copy.deepcopy(self.original)
        edited['blocks'][0]['shots'][0]['label'] = '改画面'
        self.assertEqual(self.save(edited)['script'], '')

    def test_failed_protection_write_then_retry_keeps_human_edit_protected(self):
        save_json = pv.save_json
        def fail_request(path, value):
            if Path(path) == self.job / 'request.json':
                raise OSError('injected request write failure')
            return save_json(path, value)
        with patch.object(pv, 'save_json', side_effect=fail_request):
            with self.assertRaises(HTTPError):
                self.save(draft(EDITED))
        self.assertEqual(pv.load_json(self.job / 'analysis/studio_plan.json'), self.original)
        self.assertEqual(self.save(draft(EDITED))['script'], EDITED)

    def test_interrupted_plan_write_leaves_protection_and_rejects_old_narration(self):
        save_json = pv.save_json
        def fail_plan(path, value):
            if Path(path) == self.job / 'analysis/studio_plan.json':
                raise OSError('injected plan write failure')
            return save_json(path, value)
        with patch.object(pv, 'save_json', side_effect=fail_plan):
            with self.assertRaises(HTTPError):
                self.save(draft(EDITED))
        protected = pv.load_json(self.job / 'request.json')['script']
        self.assertEqual(protected, EDITED)
        with self.assertRaisesRegex(ValueError, '给定文案'):
            engine.validate(pv.load_json(self.job / 'analysis/studio_plan.json'), [], protected)
        self.assertEqual(self.save(draft(EDITED))['script'], EDITED)

    def test_automatic_repair_cannot_revert_the_saved_human_edit(self):
        human_plan = draft(EDITED)
        self.save(human_plan)
        request = pv.load_json(self.job / 'request.json')
        blocked = {'ready': False, 'summary': '请修镜头标签',
                   'issues': [{'severity': 'error', 'block_id': 'b1', 'reason': '请修镜头标签'}]}
        pv.save_json(self.job / 'review.json', blocked)
        candidate = draft(ORIGINAL)
        candidate['blocks'][0]['shots'][0]['label'] = '标签已修'
        with patch.object(engine, 'call_ai', return_value=candidate), \
             patch.object(engine, 'review_plan', return_value={'ready': True, 'summary': 'fixture', 'issues': []}):
            accepted, review = repair_plan_once(self.job, human_plan, [], request, blocked)
        self.assertEqual(accepted['blocks'][0]['narration'], EDITED)
        self.assertFalse(review['ready'])
        self.assertEqual(pv.load_json(self.job / 'analysis/studio_plan.json')['blocks'][0]['narration'], EDITED)


class PortResponseTests(unittest.TestCase):
    def test_non_studio_health_json_is_not_a_compatible_server(self):
        for response in (None, [], 'some other application', 123, True):
            with self.subTest(response=response):
                self.assertFalse(server.compatible_server(response))


class JobListTests(HTTPFixture):
    # Reuse the isolated real HTTP server; no model or worker is involved.
    def listing(self):
        with urlopen(f'http://127.0.0.1:{self.http.server_port}/api/jobs', timeout=5) as response:
            return json.load(response)['jobs']

    def test_history_listing_does_not_rehash_all_video_bytes(self):
        from studio_revision import file_hash, render_settings_hash
        (self.job / 'output').mkdir()
        (self.job / 'output/video.mp4').write_bytes(b'fixture bytes' * 10000)
        pv.save_json(self.job / 'project.json', {'fixture': True})
        pv.save_json(self.job / 'output/render_receipt.json', {
            'plan_hash': engine.plan_hash(self.original),
            'settings_hash': render_settings_hash(pv.load_json(self.job / 'request.json')),
            'video_sha256': file_hash(self.job / 'output/video.mp4'),
            'project_sha256': file_hash(self.job / 'project.json')})
        with patch('studio_revision.file_hash', wraps=file_hash) as read_video:
            jobs = self.listing()
        self.assertEqual(jobs[0]['title'], self.original['title'])
        read_video.assert_not_called()

    def test_one_invalid_job_record_does_not_break_all_history(self):
        bad = self.root / 'jobs' / 'broken'
        bad.mkdir()
        pv.save_json(bad / 'job.json', [])
        jobs = self.listing()
        self.assertIn('editable', [item['id'] for item in jobs])

    def test_opening_invalid_job_returns_json_error_instead_of_connection_drop(self):
        pv.save_json(self.job / 'job.json', [])
        with self.assertRaises(HTTPError) as error:
            urlopen(f'http://127.0.0.1:{self.http.server_port}/api/job?id=editable', timeout=5)
        with error.exception as response:
            self.assertEqual(response.code, 400)
            self.assertIn('任务状态', json.load(response)['error'])

    def test_history_limit_does_not_load_old_hidden_jobs(self):
        for index in range(45):
            job = self.root / 'jobs' / f'fixture_{index:03}'
            (job / 'analysis').mkdir(parents=True)
            pv.save_json(job / 'job.json', {'engine': 'studio', 'status': 'prepared'})
            pv.save_json(job / 'analysis/studio_plan.json', {'title': f'Fixture {index}'})
        with patch.object(server, 'recover_interrupted_job', wraps=server.recover_interrupted_job) as recover:
            self.assertEqual(len(self.listing()), 40)
        self.assertLessEqual(recover.call_count, 40)


class UploadInterruptionTests(HTTPFixture):
    def test_interrupted_upload_does_not_leave_partial_file(self):
        with socket.create_connection(('127.0.0.1', self.http.server_port), timeout=5) as client:
            client.sendall((f'POST /api/upload HTTP/1.0\r\nHost: 127.0.0.1:{self.http.server_port}\r\n'
                'X-Filename: notes.txt\r\nContent-Length: 100\r\n\r\nabc').encode())
            client.shutdown(socket.SHUT_WR)
            response = b''
            while chunk := client.recv(4096):
                response += chunk
        self.assertIn(b'400', response.split(b'\r\n', 1)[0])
        self.assertEqual(list((self.root / 'uploads').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
