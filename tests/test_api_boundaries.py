"""Malformed HTTP payloads must be rejected before creating or changing jobs."""
import copy
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPResponse
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import paper_video as pv
import studio_engine as engine
import studio_server as server


class APIBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root / 'jobs' / 'editable'
        (self.job / 'analysis').mkdir(parents=True)
        self.plan = {'title': '边界检查', 'summary': '测试', 'source_issues': [], 'unused_sources': [],
            'blocks': [{'id': 'b1', 'chapter': '过程', 'narration': '人工保留的文稿。', 'evidence': [],
                'shots': [{'kind': 'card', 'source_id': '', 'in': 0, 'duration': 4,
                    'bbox': [], 'label': '过程', 'card_text': '测试', 'cue': ''}]}]}
        engine.validate(self.plan, [])
        pv.save_json(self.job / 'job.json', {'engine': 'studio', 'status': 'prepared'})
        pv.save_json(self.job / 'request.json', {'backend': 'codex', 'script': '人工保留的文稿。'})
        pv.save_json(self.job / 'analysis/studio_plan.json', self.plan)
        pv.save_json(self.job / 'analysis/sources.json', [])
        for module, name, value in ((server, 'ROOT', self.root), (engine, 'ROOT', self.root),
                                     (server, 'INBOX', self.root / 'uploads')):
            patcher = patch.object(module, name, value)
            patcher.start(); self.addCleanup(patcher.stop)
        self.http = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        self.http.manager = server.Manager()
        patcher = patch.object(self.http.manager, 'start')
        self.start = patcher.start(); self.addCleanup(patcher.stop)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.base = f'http://127.0.0.1:{self.http.server_port}'

    def state(self):
        return {str(path.relative_to(self.root)): path.read_bytes()
                for path in self.root.rglob('*.json')}

    def post(self, path, data):
        request = Request(self.base + path, data=json.dumps(data).encode(),
                          headers={'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def reject_unchanged(self, path, data):
        before = self.state()
        status, body = self.post(path, data)
        self.assertEqual(status, 400, body)
        self.assertIsInstance(body.get('error'), str)
        self.assertTrue(body['error'].strip())
        self.assertEqual(self.state(), before)
        self.start.assert_not_called()

    def test_bad_create_field_types_do_not_create_orphan_jobs(self):
        cases = {'article': (None, [], {}), 'script': (None, False, []),
                 'brief': (None, [], {}), 'uploads': (None, False, 'bad', [None], [{}]),
                 'links': (None, False, 'https://example.org', [None], [{}]),
                 'reuse_files': (None, False, [True], [-1]),
                 'key': (None, [], 123), 'model': (None, []), 'api_base': (None, []),
                 'format': ([], {}), 'export_formats': (None, 'mp4', [None])}
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.reject_unchanged('/api/create', {'article': '测试正文。', field: value})

    def test_invalid_provider_url_and_oversized_text_fail_before_creation(self):
        for changes in ({'backend': 'api', 'api_base': 'not-a-url'},
                        {'brief': 'x' * 20001}, {'article': 'x' * 40001}, {'script': 'x' * 40001}):
            with self.subTest(fields=list(changes)):
                self.reject_unchanged('/api/create', {'article': '测试正文。', **changes})

    def test_bad_job_identity_returns_json_for_every_job_action(self):
        for action in ('plan', 'render', 'resume', 'review', 'replan', 'export'):
            for identifier in (None, [], {}, 123, False):
                with self.subTest(action=action, identifier=identifier):
                    self.reject_unchanged('/api/' + action, {'job_id': identifier})

    def test_invalid_nested_render_settings_and_key_never_change_request(self):
        for changes in ({'speech': None}, {'speech': []}, {'display': None}, {'display': []},
                        {'display': {'format': []}}, {'key': None}, {'key': 42},
                        {'speech': {'voice': []}}, {'auto_repair': None}):
            with self.subTest(changes=changes):
                self.reject_unchanged('/api/render', {'job_id': self.job.name, 'model': 'changed', **changes})

    def test_invalid_plan_and_export_containers_are_readable_errors(self):
        for plan in (None, [], 'bad'):
            with self.subTest(plan=plan):
                self.reject_unchanged('/api/plan', {'job_id': self.job.name, 'plan': plan})
        for formats in (None, {}, 'wav', [None]):
            with self.subTest(formats=formats):
                self.reject_unchanged('/api/export', {'job_id': self.job.name, 'export_formats': formats})

    def test_invalid_model_test_never_reaches_external_provider(self):
        with patch('model_api.test_connection') as connect:
            for changes in ({'key': None}, {'model': []}, {'api_base': {}}, {'backend': []}):
                with self.subTest(changes=changes):
                    self.reject_unchanged('/api/test-api', changes)
            connect.assert_not_called()

    def test_damaged_upload_metadata_does_not_create_orphan_job(self):
        inbox = self.root / 'uploads'; inbox.mkdir()
        identifier = 'a' * 32 + '.txt'
        (inbox / identifier).write_text('测试资料', encoding='utf-8')
        for metadata in ([], None, {'name': 123}):
            with self.subTest(metadata=metadata):
                pv.save_json(inbox / (identifier + '.json'), metadata)
                self.reject_unchanged('/api/create', {'uploads': [identifier]})

    def test_malformed_json_and_nonstandard_numbers_are_json_errors_without_writes(self):
        for raw in (b'{', b'[]', b'null', b'\xff', b'{"article":"fixture","seconds":NaN}',
                    b'{"article":"fixture","width":Infinity}'):
            with self.subTest(raw=raw):
                before = self.state()
                request = Request(self.base + '/api/create', data=raw,
                    headers={'Content-Type': 'application/json'})
                with self.assertRaises(HTTPError) as raised:
                    urlopen(request, timeout=5)
                self.assertEqual(raised.exception.code, 400)
                self.assertTrue(json.load(raised.exception)['error'])
                self.assertEqual(self.state(), before)
                self.start.assert_not_called()

    def test_unencodable_text_and_environment_key_fail_before_writes(self):
        for changes in ({'script': '\ud800'}, {'key': 'key\0value'}, {'brief': 'bad\0text'}):
            with self.subTest(fields=list(changes)):
                self.reject_unchanged('/api/create', {'article': '正文', **changes})

    def test_invalid_preview_display_values_return_json_without_disconnect(self):
        from PIL import Image
        picture = self.job / 'image.png'
        Image.new('RGB', (64, 64), 'white').save(picture)
        video = self.job / 'clip.mp4'; video.write_bytes(b'not decoded by this boundary test')
        pv.save_json(self.job / 'analysis/sources.json', [
            {'id': 'image', 'type': 'image', 'name': 'test', 'file': str(picture)},
            {'id': 'video', 'type': 'video', 'name': 'test', 'file': str(video), 'sample_times': [0]}])
        queries = {'visual-preview': {'id': 'image', 'bbox': json.dumps([0, 0, 1, 1]),
            'beats': json.dumps([{'cue': '', 'bbox': [.1, .1, .8, .8], 'label': ''}]), 'index': '0'},
            'column-preview': {'id': 'image', 'column_crop': json.dumps({'y': [0, 1], 'columns': [[0, .4], [.6, 1]]})},
            'video-crop-preview': {'id': 'video', 'bbox': '[]', 'in': '0', 'duration': '1'}}
        for endpoint, query in queries.items():
            for invalid in ([], {}):
                with self.subTest(endpoint=endpoint, format=invalid):
                    before = self.state()
                    url = self.base + '/api/' + endpoint + '?' + urlencode({
                        'job': self.job.name, **query, 'display': json.dumps({'format': invalid})})
                    with self.assertRaises(HTTPError) as raised:
                        urlopen(url, timeout=5)
                    self.assertEqual(raised.exception.code, 400)
                    self.assertTrue(json.load(raised.exception)['error'])
                    self.assertEqual(self.state(), before)
        # Preview settings must not accidentally validate an unrelated saved voice.
        url = self.base + '/api/visual-preview?' + urlencode({'job': self.job.name,
            **queries['visual-preview'], 'display': json.dumps({
                'format': 'custom', 'width': 640, 'height': 360, 'voice': 'unused-legacy-voice'})})
        with urlopen(url, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertIn('url', json.load(response))

    def test_incomplete_valid_json_body_is_rejected_not_executed(self):
        # The bytes are valid JSON, but the declared transport body was not fully sent.
        raw = b'{"article":"fixture"}'
        before = self.state()
        with socket.create_connection(('127.0.0.1', self.http.server_port), timeout=5) as stream:
            stream.sendall((f'POST /api/create HTTP/1.1\r\nHost: 127.0.0.1:{self.http.server_port}\r\n'
                f'Content-Type: application/json\r\nContent-Length: {len(raw) + 10}\r\n\r\n').encode() + raw)
            stream.shutdown(socket.SHUT_WR)
            response = b''
            while True:
                block = stream.recv(65536)
                if not block: break
                response += block
        self.assertIn(b' 400 ', response.split(b'\r\n')[0])
        self.assertEqual(self.state(), before)
        self.start.assert_not_called()

    def test_valid_legacy_inputs_and_empty_optional_lists_still_work(self):
        status, body = self.post('/api/create', {'article': '测试正文。', 'uploads': [],
            'reuse_files': [], 'links': [], 'brief': '', 'key': '', 'seconds': '90', 'story_framework': None})
        self.assertEqual(status, 200, body)
        self.start.assert_called_once()
        request = pv.load_json(self.root / 'jobs' / body['job_id'] / 'request.json')
        self.assertEqual(request['seconds'], 90)
        self.assertEqual(request['story_framework'], 'auto')
        self.assertNotIn('key', request)

    def revision(self):
        with urlopen(self.base + '/api/job?id=' + self.job.name, timeout=5) as response:
            return json.load(response)['editor_revision']

    def test_stale_window_cannot_overwrite_a_saved_edit_or_start_render(self):
        revision = self.revision()
        self.assertRegex(revision, r'^[a-f0-9]{64}$')
        first = copy.deepcopy(self.plan)
        first['blocks'][0]['narration'] = '第一个窗口保存的人工文稿。'
        code, saved = self.post('/api/plan', {'job_id': self.job.name, 'plan': first, 'if_revision': revision})
        self.assertEqual(code, 200, saved)
        self.assertEqual(saved['editor_revision'], self.revision())
        self.assertNotEqual(saved['editor_revision'], revision)
        before = self.state()
        for path, payload in (('/api/plan', {'plan': self.plan}), ('/api/render', {'model': 'changed'})):
            with self.subTest(path=path):
                code, body = self.post(path, {'job_id': self.job.name, 'if_revision': revision, **payload})
                self.assertEqual(code, 409, body)
                self.assertIn('保留当前草稿', body['error'])
                self.assertEqual(self.state(), before)
                self.start.assert_not_called()
        code, body = self.post('/api/render', {'job_id': self.job.name, 'if_revision': saved['editor_revision']})
        self.assertEqual(code, 200, body)
        self.start.assert_called_once()

    def test_revision_tracks_editor_inputs_but_ignores_voice_only_changes(self):
        revision = self.revision()
        request = pv.load_json(self.job / 'request.json')
        request['voice'] = 'zh-CN-YunxiNeural'
        pv.save_json(self.job / 'request.json', request)
        self.assertEqual(self.revision(), revision)
        request['brief'] = '另一个窗口更新了创作要求。'
        pv.save_json(self.job / 'request.json', request)
        self.assertNotEqual(self.revision(), revision)
        self.assertEqual(self.revision(), self.revision(), 'Reading must not migrate the stored plan')

    def test_failed_save_keeps_guard_and_can_retry_after_refreshing_revision(self):
        revision = self.revision()
        plan = copy.deepcopy(self.plan)
        plan['blocks'][0]['narration'] = '保存中断后仍需保护的人工修改。'
        save_json = pv.save_json
        def fail_plan(path, value):
            if Path(path) == self.job / 'analysis/studio_plan.json':
                raise OSError('injected disk write interruption')
            return save_json(path, value)
        with patch.object(pv, 'save_json', side_effect=fail_plan):
            code, body = self.post('/api/plan', {'job_id': self.job.name, 'plan': plan, 'if_revision': revision})
        self.assertEqual(code, 400, body)
        self.assertEqual(pv.load_json(self.job / 'request.json')['script'], plan['blocks'][0]['narration'])
        refreshed = self.revision()
        self.assertNotEqual(refreshed, revision)
        code, body = self.post('/api/plan', {'job_id': self.job.name, 'plan': plan, 'if_revision': refreshed})
        self.assertEqual(code, 200, body)
        self.assertEqual(pv.load_json(self.job / 'analysis/studio_plan.json'), plan)

    def test_invalid_revision_is_rejected_before_mutation(self):
        for value in (None, [], '', 'not-a-sha256', 'a' * 65):
            with self.subTest(value=value):
                self.reject_unchanged('/api/plan', {'job_id': self.job.name, 'plan': self.plan, 'if_revision': value})


class ServerConnectionBurstTests(unittest.TestCase):
    def test_startup_burst_keeps_every_editor_script_request(self):
        # A browser can open several connections before the accept loop gets
        # another turn. Queue complete HTTP requests during that startup gap.
        http = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        self.addCleanup(http.server_close)
        paths = ['/app.js', '/drafts.js', '/video-crop.js', '/motion.js'] * 4

        def connect(path):
            client = None
            try:
                client = socket.create_connection(http.server_address, timeout=1)
                client.settimeout(5)
                client.sendall((f'GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{http.server_port}\r\n'
                                'Connection: close\r\n\r\n').encode('ascii'))
                return client, path, None
            except OSError as error:
                if client is not None:
                    client.close()
                return None, path, str(error)

        with ThreadPoolExecutor(max_workers=len(paths)) as clients:
            pending = list(clients.map(connect, paths))
        for client, _, _ in pending:
            if client is not None:
                self.addCleanup(client.close)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.assertEqual([error for _, _, error in pending if error], [])
        for client, path, _ in pending:
            with self.subTest(path=path), HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), (server.WEB / path.lstrip('/')).read_bytes())


if __name__ == '__main__':
    unittest.main()
