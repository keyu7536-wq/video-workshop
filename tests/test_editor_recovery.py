"""Real browser reloads preserve local edits without replacing newer server data."""
import contextlib
import copy
import importlib.util
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import paper_video as pv
import studio_server as server


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'Playwright is not installed')
class EditorRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.resources = contextlib.ExitStack(); cls.addClassCleanup(cls.resources.close)
        cls.root = Path(cls.resources.enter_context(tempfile.TemporaryDirectory())).resolve()
        (cls.root / 'jobs').mkdir()
        cls.resources.enter_context(patch.object(server, 'ROOT', cls.root))
        cls.resources.enter_context(patch.object(server, 'INBOX', cls.root / 'uploads'))
        cls.resources.enter_context(patch.object(server.engine, 'ROOT', cls.root))
        cls.http = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.http.manager = server.Manager()
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True); cls.thread.start()
        cls.resources.callback(cls.thread.join); cls.resources.callback(cls.http.server_close)
        cls.resources.callback(cls.http.shutdown)
        cls.base = f'http://127.0.0.1:{cls.http.server_port}'
        cls.playwright = sync_playwright().start(); cls.resources.callback(cls.playwright.stop)
        edge = Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')
        try:
            cls.browser = cls.playwright.chromium.launch(headless=True,
                **({'executable_path': str(edge)} if edge.is_file() else {}))
        except Exception as exc:
            raise unittest.SkipTest(f'Headless browser unavailable: {exc}')
        cls.resources.callback(cls.browser.close)

    def setUp(self):
        self.plan = {'title': '恢复测试', 'summary': '测试', 'source_issues': [], 'unused_sources': [],
            'blocks': [{'id': 'b1', 'chapter': '过程', 'narration': '服务端保存的文稿。', 'evidence': [],
                'shots': [{'kind': 'card', 'source_id': '', 'in': 0, 'duration': 4,
                    'bbox': [], 'label': '过程', 'card_text': '原卡片', 'cue': ''}]}]}
        for name in ('alpha', 'beta'):
            job = self.root / 'jobs' / name; (job / 'analysis').mkdir(parents=True, exist_ok=True)
            plan = copy.deepcopy(self.plan); plan['title'] = name
            pv.save_json(job / 'analysis/studio_plan.json', plan)
            pv.save_json(job / 'analysis/sources.json', [])
            pv.save_json(job / 'job.json', {'engine': 'studio', 'status': 'prepared'})
            pv.save_json(job / 'request.json', {'format': 'landscape', 'backend': 'codex',
                'brief': name + '要求', 'files': [], 'script': ''})
        self.context = self.browser.new_context(viewport={'width': 1440, 'height': 1000})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page(); self.page.set_default_timeout(5000)
        self.errors = []; self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.goto(self.base, wait_until='networkidle')

    def open_job(self, name='alpha'):
        self.page.locator(f'[data-job="{name}"]').click()
        self.page.wait_for_function('(id)=>state.job?.id===id', arg=name)
        self.page.wait_for_selector('[data-narration="0"]')

    def reload_job(self):
        self.page.reload(wait_until='networkidle')
        self.page.wait_for_selector('[data-narration="0"]')

    def test_unsaved_narration_and_shot_survive_refresh_without_server_write(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('尚未提交，刷新后也要保留。')
        self.page.locator('[data-shot="0,0"]').click()
        self.page.locator('#shotCardText').fill('改过的卡片')
        self.page.locator('#shotForm button[type="submit"]').click()
        self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '尚未提交，刷新后也要保留。')
        self.assertEqual(self.page.evaluate('state.job.plan.blocks[0].shots[0].card_text'), '改过的卡片')
        self.assertTrue(self.page.evaluate('state.dirty'))
        stored = pv.load_json(self.root / 'jobs/alpha/analysis/studio_plan.json')
        self.assertEqual(stored['blocks'][0]['narration'], '服务端保存的文稿。')
        self.assertEqual(self.errors, [])

    def test_failed_save_then_reload_restores_the_unsaved_text(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('保存失败，不能丢掉这段话。')
        self.page.route('**/api/plan', lambda route: route.fulfill(status=503,
            content_type='application/json', body='{"error":"temporary failure"}'))
        self.page.locator('#savePlan').click()
        self.page.wait_for_function('document.getElementById("toast").textContent.includes("temporary failure")')
        self.page.unroute('**/api/plan')
        self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '保存失败，不能丢掉这段话。')
        self.page.locator('#savePlan').click()
        self.page.wait_for_function('!state.dirty')
        self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '保存失败，不能丢掉这段话。')
        self.assertFalse(self.page.evaluate('state.dirty'))

    def test_changed_server_plan_does_not_get_overwritten_by_local_draft(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('这个本机草稿需要保留供比较。')
        changed = copy.deepcopy(self.plan); changed['title'] = 'alpha'
        changed['blocks'][0]['narration'] = '另一个窗口已经保存了更新。'
        pv.save_json(self.root / 'jobs/alpha/analysis/studio_plan.json', changed)
        self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '另一个窗口已经保存了更新。')
        self.assertFalse(self.page.evaluate('state.dirty'))
        self.assertIn('版本', self.page.locator('#draftStatus').inner_text())
        with self.page.expect_download() as downloaded:
            self.page.locator('#draftStatus [data-draft-download]').first.click()
        self.assertIn('这个本机草稿需要保留供比较。', Path(downloaded.value.path()).read_text('utf-8'))

    def test_typing_during_save_keeps_newer_draft_on_the_new_server_revision(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('已经提交的第一版。')
        held = []
        def hold(route):
            held.append((route, route.fetch()))
            self.page.evaluate('window.__heldSave=true')
        self.page.route('**/api/plan', hold)
        self.page.locator('#savePlan').click()
        self.page.wait_for_function('window.__heldSave===true')
        self.assertEqual(len(held), 1)
        self.page.locator('[data-narration="0"]').fill('请求返回前继续改的第二版。')
        held[0][0].fulfill(response=held[0][1])
        self.page.wait_for_function('!state.saving')
        self.page.unroute('**/api/plan')
        self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '请求返回前继续改的第二版。')
        self.assertTrue(self.page.evaluate('state.dirty'))
        self.page.locator('#savePlan').click()
        self.page.wait_for_function('!state.dirty')
        self.assertTrue(self.page.locator('#draftStatus').is_hidden())

    def test_two_tabs_cannot_overwrite_a_newer_server_save(self):
        self.open_job()
        other = self.page.context.new_page(); self.addCleanup(other.close)
        other.goto(self.base + '/?job=alpha', wait_until='networkidle')
        other.wait_for_selector('[data-narration="0"]')
        self.page.locator('[data-narration="0"]').fill('第一个窗口的新版本。')
        self.page.locator('#savePlan').click(); self.page.wait_for_function('!state.dirty')
        other.locator('[data-narration="0"]').fill('第二个窗口的未合并草稿。')
        with other.expect_response(lambda response: '/api/plan' in response.url) as response:
            other.locator('#savePlan').click()
        self.assertEqual(response.value.status, 409)
        self.assertTrue(other.evaluate('state.dirty'))
        self.assertEqual(other.locator('[data-narration="0"]').input_value(), '第二个窗口的未合并草稿。')
        stored = pv.load_json(self.root / 'jobs/alpha/analysis/studio_plan.json')
        self.assertEqual(stored['blocks'][0]['narration'], '第一个窗口的新版本。')

    def test_two_tabs_keep_separate_unsaved_drafts_on_reload(self):
        self.open_job()
        other = self.page.context.new_page(); self.addCleanup(other.close)
        other.goto(self.base + '/?job=alpha', wait_until='networkidle')
        other.wait_for_selector('[data-narration="0"]')
        self.page.locator('[data-narration="0"]').fill('属于第一个窗口。')
        other.locator('[data-narration="0"]').fill('属于第二个窗口。')
        self.reload_job()
        other.reload(wait_until='networkidle'); other.wait_for_selector('[data-narration="0"]')
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '属于第一个窗口。')
        self.assertEqual(other.locator('[data-narration="0"]').input_value(), '属于第二个窗口。')

    def test_lost_success_response_is_confirmed_from_server_after_reload(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('服务器已保存，确认响应丢失。')
        def lose_response(route):
            response = route.fetch()
            self.assertEqual(response.status, 200)
            route.abort('failed')
        self.page.route('**/api/plan', lose_response)
        self.page.locator('#savePlan').click(); self.page.wait_for_function('!state.saving')
        self.assertTrue(self.page.evaluate('state.dirty'))
        self.page.unroute('**/api/plan'); self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '服务器已保存，确认响应丢失。')
        self.assertFalse(self.page.evaluate('state.dirty'))
        self.assertTrue(self.page.locator('#draftStatus').is_hidden())

    def test_storage_quota_failure_keeps_text_and_offers_download(self):
        self.open_job()
        self.page.evaluate('''()=>{const save=Storage.prototype.setItem;
            Storage.prototype.setItem=function(key,value){if(key.startsWith('video-workshop-draft-v1:'))throw new DOMException('quota','QuotaExceededError');return save.call(this,key,value);};}''')
        self.page.locator('[data-narration="0"]').fill('空间不足时也不能丢失。')
        self.assertIn('未能保存', self.page.locator('#draftStatus').inner_text())
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '空间不足时也不能丢失。')
        with self.page.expect_download() as downloaded:
            self.page.locator('#draftStatus [data-draft-download]').first.click()
        self.assertIn('空间不足时也不能丢失。', Path(downloaded.value.path()).read_text('utf-8'))
        self.assertEqual(self.errors, [])

    def test_new_article_restores_but_attachments_are_not_falsely_restored(self):
        self.page.locator('#article').fill('这是刷新前粘贴的文章正文。')
        self.page.locator('#brief').fill('保持事实，讲清楚。')
        self.page.locator('#fileInput').set_input_files({'name': '材料.txt', 'mimeType': 'text/plain', 'buffer': b'fixture source'})
        self.page.wait_for_function('state.uploads.length===1&&!state.uploads[0].loading')
        self.page.locator('#openSettings').click(); self.page.locator('#backend').select_option('api')
        self.page.locator('#apiKey').fill('private-test-token-never-store')
        self.page.locator('#settingsForm button[type="submit"]').click()
        self.page.reload(wait_until='networkidle')
        self.assertEqual(self.page.locator('#article').input_value(), '这是刷新前粘贴的文章正文。')
        self.assertEqual(self.page.locator('#brief').input_value(), '保持事实，讲清楚。')
        self.assertEqual(self.page.evaluate('state.uploads.length'), 0)
        self.assertIn('重新添加附件', self.page.locator('#inputDraftStatus').inner_text())
        self.assertNotIn('private-test-token-never-store', self.page.evaluate('JSON.stringify({...localStorage,...sessionStorage})'))

    def test_nonexistent_job_url_is_an_actionable_error_not_an_uncaught_exception(self):
        self.page.goto(self.base + '/?job=missing', wait_until='networkidle')
        self.assertIn('找不到该任务', self.page.locator('#toast').inner_text())
        self.assertTrue(self.page.locator('#createButton').is_enabled())
        self.assertEqual(self.errors, [])

    def test_opening_a_second_tab_does_not_adopt_or_delete_the_first_tabs_draft(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('第一窗口仍在编辑，不应被第二窗口搬走。')
        original_keys = self.page.evaluate('Object.keys(localStorage).filter(key=>key.startsWith(draftPrefix+"alpha:"))')
        other = self.context.new_page(); self.addCleanup(other.close)
        other.goto(self.base + '/?job=alpha', wait_until='networkidle')
        other.wait_for_selector('[data-narration="0"]')
        self.assertEqual(other.locator('[data-narration="0"]').input_value(), '服务端保存的文稿。')
        self.assertFalse(other.evaluate('state.dirty'))
        self.assertEqual(other.evaluate('Object.keys(localStorage).filter(key=>key.startsWith(draftPrefix+"alpha:"))'), original_keys)
        other.locator('#draftStatus [data-draft-restore]').first.click()
        self.assertEqual(other.locator('[data-narration="0"]').input_value(), '第一窗口仍在编辑，不应被第二窗口搬走。')
        for key in original_keys:
            self.assertTrue(other.evaluate('(key)=>localStorage.getItem(key)!==null', key))

    def test_cloned_session_storage_in_popup_cannot_take_ownership_of_original_draft(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('弹出窗口也不能接管这个草稿。')
        original_keys = self.page.evaluate('Object.keys(localStorage).filter(key=>key.startsWith(draftPrefix+"alpha:"))')
        popup_errors = []
        self.context.on('page', lambda page: page.on('pageerror', lambda error: popup_errors.append(str(error))))
        with self.page.expect_popup() as popup:
            self.page.evaluate('window.open("/?job=alpha", "_blank")')
        other = popup.value; self.addCleanup(other.close)
        other.wait_for_selector('[data-narration="0"]', timeout=5000)
        self.assertEqual(other.locator('[data-narration="0"]').input_value(), '服务端保存的文稿。')
        self.assertEqual(other.evaluate('Object.keys(localStorage).filter(key=>key.startsWith(draftPrefix+"alpha:"))'), original_keys)
        self.assertEqual(popup_errors, [])

    def test_voice_and_display_only_edits_survive_reload(self):
        self.open_job()
        self.page.locator('[data-tab="create"]').click()
        self.page.locator('#voice').select_option('zh-CN-YunxiNeural')
        self.page.locator('#format').select_option('square')
        self.assertFalse(self.page.evaluate('state.dirty'))
        self.reload_job()
        self.assertEqual(self.page.locator('#voice').input_value(), 'zh-CN-YunxiNeural')
        self.assertEqual(self.page.locator('#format').input_value(), 'square')
        self.assertFalse(self.page.evaluate('state.dirty'))
        self.assertFalse(self.page.locator('#draftStatus').is_hidden())

    def test_saving_narration_does_not_discard_unsubmitted_render_options(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('正文已提交，配音设置还没有提交。')
        self.page.locator('[data-tab="create"]').click()
        self.page.locator('#voice').select_option('zh-CN-YunxiNeural')
        self.page.locator('[data-tab="editor"]').click()
        self.page.locator('#savePlan').click(); self.page.wait_for_function('!state.dirty')
        self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '正文已提交，配音设置还没有提交。')
        self.assertEqual(self.page.locator('#voice').input_value(), 'zh-CN-YunxiNeural')
        self.assertFalse(self.page.locator('#draftStatus').is_hidden())

    def test_external_render_settings_change_is_a_draft_conflict(self):
        self.open_job()
        self.page.locator('[data-tab="create"]').click()
        self.page.locator('#voice').select_option('zh-CN-YunxiNeural')
        request_path = self.root / 'jobs/alpha/request.json'
        request = pv.load_json(request_path); request['voice'] = 'zh-CN-XiaoxiaoNeural'
        pv.save_json(request_path, request)
        self.reload_job()
        self.assertEqual(self.page.locator('#voice').input_value(), 'zh-CN-XiaoxiaoNeural')
        self.assertIn('版本', self.page.locator('#draftStatus').inner_text())

    def test_cancel_waiting_message_does_not_claim_process_has_exited(self):
        self.open_job()
        self.page.route('**/api/cancel', lambda route: route.fulfill(content_type='application/json',
            body='{"requested":true,"active":true,"stopped":false}'))
        self.page.route('**/api/status', lambda route: route.fulfill(content_type='application/json',
            body='{"active":true,"job_id":"alpha","logs":[]}'))
        self.page.evaluate('poll()')
        self.page.locator('#cancelTask').click()
        self.page.wait_for_function('document.getElementById("toast").textContent.includes("等待制作进程结束")')
        self.assertNotIn('已停止制作', self.page.locator('#toast').inner_text())

    def test_stale_export_links_are_hidden_but_current_mp4_remains_available(self):
        self.open_job()
        # Only the presentation contract is simulated here; manifest version
        # detection and real media generation have their own backend tests.
        self.page.evaluate('''()=>{state.job.can_export=true;state.job.video_url='/files/alpha/output/video.mp4';
            state.job.exports={stale:true,files:[{name:'旧 MOV',path:'output/old.mov'}]};renderOutput();}''')
        self.assertEqual(self.page.locator('#downloadLinks a[href$="old.mov"]').count(), 0)
        self.assertEqual(self.page.locator('#downloadLinks a[href$="video.mp4"]').count(), 1)
        self.assertEqual(self.page.locator('#downloadLinks a[href$="subtitles.srt"]').count(), 1)
        self.assertIn('其他格式需要重新导出', self.page.locator('#downloadLinks').inner_text())

    def test_malformed_stored_draft_does_not_replace_the_server_editor(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('损坏的草稿记录不能盖住服务端稿件。')
        self.page.add_init_script('''(()=>{for(const key of Object.keys(localStorage).filter(key=>key.startsWith('video-workshop-draft-v1:alpha:'))){
            const record=JSON.parse(localStorage.getItem(key));record.body.plan.blocks[0].evidence=[{quote:null}];
            localStorage.setItem(key,JSON.stringify(record));}})()''')
        self.reload_job()
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '服务端保存的文稿。')
        self.assertFalse(self.page.evaluate('state.dirty'))
        self.assertEqual(self.errors, [])

    def test_failed_startup_script_shows_reload_and_keeps_existing_draft(self):
        self.open_job()
        self.page.locator('[data-narration="0"]').fill('加载失败后重新打开，草稿还在。')
        for script in ('app.js', 'motion.js'):
            with self.subTest(script=script):
                self.page.route('**/' + script, lambda route: route.abort('connectionrefused'))
                self.page.reload(wait_until='networkidle')
                self.page.wait_for_selector('#startupFailure[open]')
                self.assertIn('重新加载', self.page.locator('#startupFailure').inner_text())
                self.assertTrue(self.page.locator('#createButton').is_disabled())
                self.page.unroute('**/' + script)
                self.page.locator('#startupReload').click()
                self.page.wait_for_selector('[data-narration="0"]')
                self.assertEqual(self.page.locator('[data-narration="0"]').input_value(), '加载失败后重新打开，草稿还在。')
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
