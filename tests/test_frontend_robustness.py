"""Browser regressions for real HTTP saves and overlapping editor interactions."""
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import paper_video as pv
import studio_server as server


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'Playwright is not installed')
class FrontendRobustnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.resources=contextlib.ExitStack();cls.addClassCleanup(cls.resources.close)
        cls.root=Path(cls.resources.enter_context(tempfile.TemporaryDirectory())).resolve()
        (cls.root/'jobs').mkdir()
        cls.resources.enter_context(patch.object(server,'ROOT',cls.root))
        cls.resources.enter_context(patch.object(server,'INBOX',cls.root/'uploads'))
        cls.resources.enter_context(patch.object(server.engine,'ROOT',cls.root))
        cls.http=server.StudioHTTPServer(('127.0.0.1',0),server.Handler)
        cls.http.manager=server.Manager()
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True);cls.thread.start()
        cls.resources.callback(cls.thread.join);cls.resources.callback(cls.http.server_close)
        cls.resources.callback(cls.http.shutdown)
        cls.base=f'http://127.0.0.1:{cls.http.server_port}'
        cls.playwright=sync_playwright().start();cls.resources.callback(cls.playwright.stop)
        executable=Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')
        try:cls.browser=cls.playwright.chromium.launch(headless=True,
            **({'executable_path':str(executable)} if executable.is_file() else {}))
        except Exception as exc:raise unittest.SkipTest(f'Headless browser unavailable: {exc}')
        cls.resources.callback(cls.browser.close)

    def setUp(self):
        self.plan={'title':'浏览器回归','summary':'测试','source_issues':[],'unused_sources':[],
            'blocks':[{'id':'b1','chapter':'过程','narration':'原始文稿。','evidence':[],
                'shots':[{'kind':'card','source_id':'','in':0,'duration':4,'bbox':[],
                    'label':'过程','card_text':'测试卡片','cue':''}]}]}
        for name in ('alpha','beta'):
            job=self.root/'jobs'/name;(job/'analysis').mkdir(parents=True,exist_ok=True)
            plan=copy.deepcopy(self.plan);plan['title']=name
            pv.save_json(job/'analysis/studio_plan.json',plan)
            pv.save_json(job/'analysis/sources.json',[])
            pv.save_json(job/'job.json',{'engine':'studio','status':'prepared'})
            pv.save_json(job/'request.json',{'format':'landscape','backend':'codex',
                'brief':name+'要求','files':[],'script':'原始文稿。'})
        self.page=self.browser.new_page(viewport={'width':1440,'height':1000})
        self.addCleanup(self.page.close);self.page.set_default_timeout(5000)
        self.errors=[];self.page.on('pageerror',lambda error:self.errors.append(str(error)))
        self.page.goto(self.base,wait_until='networkidle')

    def open_job(self,name):
        self.page.locator(f'[data-job="{name}"]').click()
        self.page.wait_for_function('(id)=>state.job?.id===id',arg=name)
        self.page.wait_for_selector(f'[data-job="{name}"].selected')

    def hold_save(self,button='savePlan'):
        pending=[]
        def hold(route):
            pending.append((route,route.fetch()))
            self.page.evaluate('window.__saveHeld=true')
        self.page.route('**/api/plan',hold)
        self.page.locator('#'+button).click()
        self.page.wait_for_function('window.__saveHeld===true')
        # Fetch completion is observable at the HTTP boundary without sleeping.
        self.assertEqual(len(pending),1)
        return pending[0]

    def test_editing_during_save_keeps_newer_draft_unsaved(self):
        self.open_job('alpha')
        self.page.locator('[data-narration="0"]').fill('提交保存的第一版。')
        route,response=self.hold_save()
        self.page.locator('[data-narration="0"]').fill('等待保存时继续写的第二版。')
        route.fulfill(response=response)
        self.page.wait_for_selector('#toast:not([hidden])')
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(),'等待保存时继续写的第二版。')
        self.assertTrue(self.page.evaluate('state.dirty'),'The newer draft was incorrectly marked saved')
        stored=pv.load_json(self.root/'jobs/alpha/analysis/studio_plan.json')
        self.assertEqual(stored['blocks'][0]['narration'],'提交保存的第一版。')
        self.assertEqual(self.errors,[])

    def test_direct_render_stops_if_narration_changes_during_its_save(self):
        self.open_job('alpha')
        self.page.locator('[data-narration="0"]').fill('点击生成时的文稿。')
        with patch.object(self.http.manager,'start') as start:
            route,response=self.hold_save('renderButton')
            self.page.locator('[data-narration="0"]').fill('生成提交期间继续修改的文稿。')
            route.fulfill(response=response)
            self.page.wait_for_selector('#toast:not([hidden])')
            start.assert_not_called()
        self.assertTrue(self.page.evaluate('state.dirty'))
        self.assertEqual(self.page.locator('[data-narration="0"]').input_value(),'生成提交期间继续修改的文稿。')
        self.assertTrue(self.page.locator('#renderButton').is_enabled())
        self.assertEqual(self.errors,[])

    def test_delayed_save_does_not_change_newly_selected_job(self):
        self.open_job('alpha')
        self.page.locator('[data-narration="0"]').fill('只属于alpha的修改。')
        route,response=self.hold_save()
        self.page.on('dialog',lambda dialog:dialog.accept())
        self.open_job('beta')
        before=self.page.evaluate('JSON.stringify(state.job)')
        route.fulfill(response=response)
        self.page.wait_for_function('!state.dirty')
        self.assertEqual(self.page.evaluate('JSON.stringify(state.job)'),before)
        self.assertEqual(self.errors,[])

    def test_latest_task_selection_wins_when_responses_arrive_out_of_order(self):
        held=[]
        self.page.route('**/api/job?id=alpha',lambda route:held.append((route,route.fetch())))
        self.page.locator('[data-job="alpha"]').click()
        self.open_job('beta')
        self.assertEqual(len(held),1)
        route,response=held[0];route.fulfill(response=response)
        self.page.wait_for_load_state('networkidle')
        self.assertEqual(self.page.evaluate('state.job.id'),'beta')
        self.assertEqual(self.page.locator('#projectName').inner_text(),'beta')
        self.assertEqual(self.errors,[])

    def test_corrupt_cached_settings_do_not_break_new_project(self):
        self.open_job('alpha')
        self.page.evaluate("localStorage.setItem('video-workshop-settings','{broken')")
        self.page.locator('#newProject').click()
        self.assertEqual(self.errors,[])
        self.assertTrue(self.page.locator('#view-create').is_visible())
        self.assertEqual(self.page.locator('#projectName').inner_text(),'新的视频')

    def test_old_protocol_blocks_save_render_and_replan_without_losing_edits(self):
        self.open_job('alpha')
        draft='旧后台必须拒绝提交，并保留我刚刚编辑的文稿。'
        self.page.locator('[data-narration="0"]').fill(draft)
        before=(self.root/'jobs/alpha/analysis/studio_plan.json').read_bytes()
        self.page.route('**/api/health',lambda route:route.fulfill(json={
            'app':'video-workshop','version':server.PROTOCOL_VERSION-1,'release':'previous'}))
        mutations=[]
        self.page.on('request',lambda request:mutations.append(request.url) if request.method=='POST' else None)
        with patch.object(self.http.manager,'start') as start:
            for button in ('savePlan','renderButton','replan'):
                with self.subTest(button=button):
                    with self.page.expect_response(lambda response:response.url.endswith('/api/health')) as checked:
                        self.page.locator('#'+button).click()
                    checked.value.finished()
                    self.page.wait_for_function('!state.saving&&!state.rendering&&!state.creating&&!state.active')
                    self.assertEqual(mutations,[])
                    self.assertEqual(self.page.evaluate('state.job.id'),'alpha')
                    self.assertTrue(self.page.evaluate('state.dirty'))
                    self.assertEqual(self.page.locator('[data-narration="0"]').input_value(),draft)
                    message=self.page.locator('#toast').inner_text()
                    self.assertIn('重启',message);self.assertIn('刷新',message)
            start.assert_not_called()
        self.assertEqual((self.root/'jobs/alpha/analysis/studio_plan.json').read_bytes(),before)
        self.assertEqual(self.errors,[])

    def test_old_protocol_blocks_create_without_losing_source_text(self):
        self.page.route('**/api/health',lambda route:route.fulfill(json={
            'app':'video-workshop','version':server.PROTOCOL_VERSION-1,'release':'previous'}))
        article='旧后台不能创建新任务，必须保留这段输入资料。'
        self.page.locator('#article').fill(article)
        mutations=[]
        self.page.on('request',lambda request:mutations.append(request.url) if request.method=='POST' else None)
        with patch.object(self.http.manager,'start') as start:
            with self.page.expect_response(lambda response:response.url.endswith('/api/health')) as checked:
                self.page.locator('#createButton').click()
            checked.value.finished();self.page.wait_for_function('!state.creating')
            start.assert_not_called()
        self.assertEqual(mutations,[])
        self.assertIsNone(self.page.evaluate('state.job'))
        self.assertEqual(self.page.locator('#article').input_value(),article)
        message=self.page.locator('#toast').inner_text()
        self.assertIn('重启',message);self.assertIn('刷新',message)
        self.assertEqual(self.errors,[])

    def test_nonstudio_health_cannot_authorize_creation(self):
        mutations=[]
        self.page.on('request',lambda request:mutations.append(request.url) if request.method=='POST' else None)
        with patch.object(self.http.manager,'start') as start:
            for health in ({'app':'another-local-service','version':server.PROTOCOL_VERSION},None,{},
                           {'version':server.PROTOCOL_VERSION},{'app':'video-workshop'},
                           {'app':'video-workshop','version':None},
                           {'app':'video-workshop','version':str(server.PROTOCOL_VERSION)},
                           {'app':'video-workshop','version':True},
                           {'app':'video-workshop','version':server.PROTOCOL_VERSION+.5}):
                with self.subTest(health=health):
                    self.page.unroute('**/api/health')
                    self.page.route('**/api/health',lambda route:route.fulfill(
                        body=json.dumps(health),content_type='application/json'))
                    self.page.locator('#article').fill('身份校验测试资料。')
                    with self.page.expect_response(lambda response:response.url.endswith('/api/health')) as checked:
                        self.page.locator('#createButton').click()
                    checked.value.finished();self.page.wait_for_function('!state.creating')
                    start.assert_not_called()
                    self.assertEqual(mutations,[])
                    self.assertIsNone(self.page.evaluate('state.job'))
                    self.assertIn('视频工坊',self.page.locator('#toast').inner_text())
        self.assertEqual(self.errors,[])

    def test_current_protocol_allows_save_render_and_create(self):
        health=self.page.request.get(self.base+'/api/health').json()
        self.assertEqual(health['app'],'video-workshop');self.assertEqual(health['version'],server.PROTOCOL_VERSION)
        self.open_job('alpha')
        draft='与新版后台兼容的人工修改文稿。'
        self.page.locator('[data-narration="0"]').fill(draft)
        self.page.locator('#savePlan').click();self.page.wait_for_function('!state.dirty')
        self.assertEqual(pv.load_json(self.root/'jobs/alpha/analysis/studio_plan.json')['blocks'][0]['narration'],draft)
        with patch.object(self.http.manager,'start') as start:
            with self.page.expect_response(lambda response:response.url.endswith('/api/render')) as response:
                self.page.locator('#renderButton').click()
            self.assertEqual(response.value.status,200)
            self.page.wait_for_function('!state.active')
            self.page.locator('#newProject').click()
            self.page.locator('#article').fill('新后台接受这份新建资料。')
            with self.page.expect_response(lambda response:response.url.endswith('/api/create')) as response:
                self.page.locator('#createButton').click()
            self.assertEqual(response.value.status,200)
            self.assertEqual([call.args[1] for call in start.call_args_list],['render','prepare'])
        self.assertEqual(self.errors,[])

    def test_multiple_file_uploads_all_finish_before_input_reset(self):
        self.page.locator('#fileInput').set_input_files([
            {'name':'first.txt','mimeType':'text/plain','buffer':b'first document'},
            {'name':'second.txt','mimeType':'text/plain','buffer':b'second document'}])
        self.page.wait_for_function('state.uploads.every(file=>!file.loading)')
        self.assertEqual(self.page.evaluate('state.uploads.map(file=>file.name)'),['first.txt','second.txt'])
        self.assertEqual(len(list((self.root/'uploads').glob('*.txt'))),2)
        self.assertEqual(self.errors,[])

    def image_upload(self,name='preview.png'):
        from PIL import Image
        content=io.BytesIO();Image.new('RGB',(8,8),'blue').save(content,format='PNG')
        return {'name':name,'mimeType':'image/png','buffer':content.getvalue()}

    def blob_fetchable(self,url):
        return self.page.evaluate('async url=>{try{return (await fetch(url)).ok;}catch(_){return false;}}',url)

    def upload_preview(self,name='preview.png'):
        self.page.locator('#fileInput').set_input_files(self.image_upload(name))
        self.page.wait_for_function('state.uploads.length===1&&!state.uploads[0].loading')
        url=self.page.evaluate('state.uploads[0].previewURL')
        self.assertTrue(self.blob_fetchable(url))
        return url

    def test_removing_attachment_releases_its_live_blob_url(self):
        url=self.upload_preview()
        self.page.locator('#attachments [data-remove]').click()
        self.assertFalse(self.blob_fetchable(url),'Removed attachment still retains its Blob URL')
        self.assertEqual(self.errors,[])

    def test_new_project_task_switch_and_replan_release_upload_blob_urls(self):
        url=self.upload_preview('new-project.png')
        self.page.locator('#newProject').click()
        with self.subTest(action='new-project'):self.assertFalse(self.blob_fetchable(url))
        url=self.upload_preview('switch-task.png')
        self.open_job('alpha')
        with self.subTest(action='switch-task'):self.assertFalse(self.blob_fetchable(url))
        self.page.locator('[data-tab="create"]').click()
        url=self.upload_preview('replan.png')
        self.page.locator('[data-tab="editor"]').click()
        with patch.object(self.http.manager,'start'):
            self.page.locator('#replan').click()
            self.page.wait_for_function("state.job?.id&&state.job.id!=='alpha'")
        with self.subTest(action='replan'):self.assertFalse(self.blob_fetchable(url))
        self.assertEqual(self.errors,[])

    def test_failed_upload_releases_its_preview_blob(self):
        held=[]
        self.page.route('**/api/upload',lambda route:held.append(route))
        self.page.locator('#fileInput').set_input_files(self.image_upload('failed.png'))
        self.page.wait_for_function('state.uploads.length===1&&Boolean(state.uploads[0].previewURL)')
        url=self.page.evaluate('state.uploads[0].previewURL')
        self.assertTrue(self.blob_fetchable(url));self.assertEqual(len(held),1)
        held[0].fulfill(status=503,json={'error':'测试上传失败'})
        self.page.wait_for_function('state.uploads.length===0')
        self.assertFalse(self.blob_fetchable(url))
        self.assertEqual(self.errors,[])

    def test_cancelled_upload_failure_does_not_release_new_projects_preview(self):
        held=[]
        def hold_first(route):
            if not held:held.append(route)
            else:route.continue_()
        self.page.route('**/api/upload',hold_first)
        self.page.locator('#fileInput').set_input_files(self.image_upload('old-loading.png'))
        self.page.wait_for_function('state.uploads.length===1&&Boolean(state.uploads[0].previewURL)')
        old_url=self.page.evaluate('state.uploads[0].previewURL')
        self.assertTrue(self.blob_fetchable(old_url))
        self.page.locator('#newProject').click()
        self.assertFalse(self.blob_fetchable(old_url))
        new_url=self.upload_preview('new-project.png')
        with self.page.expect_response(lambda response:response.url.endswith('/api/upload') and response.status==503):
            held[0].fulfill(status=503,json={'error':'旧任务延迟上传失败'})
        self.page.wait_for_load_state('networkidle')
        self.assertEqual(self.page.evaluate('state.uploads.map(file=>file.previewURL)'),[new_url])
        self.assertTrue(self.blob_fetchable(new_url))
        self.assertNotIn('旧任务延迟上传失败',self.page.locator('#toast').inner_text())
        self.assertEqual(self.errors,[])

    def test_new_project_does_not_receive_queued_files_from_previous_upload(self):
        held=[]
        def hold_first(route):
            if not held:
                held.append((route,route.fetch()))
                self.page.evaluate('window.__uploadHeld=true')
            else:route.continue_()
        self.page.route('**/api/upload',hold_first)
        self.page.locator('#fileInput').set_input_files([
            {'name':'old-first.txt','mimeType':'text/plain','buffer':b'first document'},
            {'name':'old-second.txt','mimeType':'text/plain','buffer':b'second document'}])
        self.page.wait_for_function('window.__uploadHeld===true')
        self.page.locator('#newProject').click()
        route,response=held[0];route.fulfill(response=response)
        self.page.wait_for_load_state('networkidle')
        self.assertEqual(self.page.evaluate('state.uploads'),[])
        self.assertEqual(self.page.locator('#attachments .file-chip').count(),0)
        self.assertEqual(self.errors,[])

    def test_double_click_create_starts_only_one_job_while_health_is_slow(self):
        held=[];started=[]
        self.page.route('**/api/health',lambda route:held.append((route,route.fetch())))
        self.page.locator('#article').fill('双击创建的独立文章资料。')
        with patch.object(self.http.manager,'start',side_effect=lambda *args:started.append(args)):
            self.page.locator('#createButton').dblclick()
            self.page.wait_for_function('document.querySelector("#article").value.length>0')
            self.assertTrue(held)
            for route,response in held:route.fulfill(response=response)
            self.page.wait_for_function('Boolean(state.job?.id)')
            self.page.wait_for_load_state('networkidle')
        self.assertEqual(len(started),1,'Double-click created more than one job')
        self.assertEqual(self.errors,[])

    def test_delayed_render_response_keeps_selected_job_and_view_unchanged(self):
        self.open_job('alpha')
        pending=[]
        def hold(route):
            pending.append((route,route.fetch()))
            self.page.evaluate('window.__renderHeld=true')
        self.page.route('**/api/render',hold)
        with patch.object(self.http.manager,'start'):
            self.page.locator('#renderButton').click()
            self.page.wait_for_function('window.__renderHeld===true')
        self.open_job('beta')
        before=self.page.evaluate('JSON.stringify(state.job)')
        route,response=pending[0];route.fulfill(response=response)
        self.page.wait_for_load_state('networkidle')
        self.assertEqual(self.page.evaluate('JSON.stringify(state.job)'),before)
        self.assertTrue(self.page.locator('#view-editor').is_visible())
        self.assertEqual(self.errors,[])

    def test_manual_edit_render_failure_reload_retry_and_real_video_download(self):
        """Keep the worker deterministic; exercise real forms, HTTP and MP4 playback."""
        from make_video import ffmpeg_path
        from studio_revision import file_hash,render_settings_hash
        media=self.root/'browser-preview.mp4'
        subprocess.run([ffmpeg_path(),'-v','error','-y','-f','lavfi','-i',
            'color=c=blue:size=320x180:rate=30','-f','lavfi','-i',
            'sine=frequency=440:sample_rate=48000','-t','1','-c:v','libx264',
            '-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart',str(media)],
            check=True,capture_output=True)
        self.open_job('alpha')
        self.page.locator('[data-shot="0,0"]').click()
        self.page.locator('#shotCardText').fill('手工修改后的卡片')
        self.page.locator('#shotForm button[type="submit"]').click()
        narration='手工修改后的文稿。失败重试时继续保留这些措辞。'
        self.page.locator('[data-narration="0"]').fill(narration)
        self.page.locator('[data-tab="create"]').click()
        self.page.locator('#voice').select_option('qwen:Dylan')
        self.assertTrue(self.page.locator('#speechRate').is_disabled())
        self.page.locator('#voice').select_option('zh-CN-YunxiNeural')
        self.page.locator('#speechRate').select_option('+25%')
        self.page.locator('#format').select_option('square')
        self.page.locator('#autoRepair').check()
        self.page.locator('[data-tab="editor"]').click()
        starts=[]
        def worker(job,action,key=''):
            starts.append((job,action,pv.load_json(job/'request.json')))
            self.http.manager.job=job
            self.http.manager.lines=['隔离测试：'+action]
            if len(starts)==1:
                pv.save_json(job/'job.json',{'engine':'studio','status':'failed',
                    'error':'测试配音服务 HTTP 503','failed_action':'render'})
                return
            (job/'output').mkdir(exist_ok=True)
            shutil.copyfile(media,job/'output/video.mp4')
            request=pv.load_json(job/'request.json');plan=pv.load_json(job/'analysis/studio_plan.json')
            pv.save_json(job/'project.json',{'blocks':[]})
            pv.save_json(job/'output/run_report.json',{'duration_seconds':1,
                'resolution':'320x180','fps':30,'shots':1,'voice':request['voice'],'rate':request['rate']})
            pv.save_json(job/'output/render_receipt.json',{'plan_hash':server.engine.plan_hash(plan),
                'settings_hash':render_settings_hash(request),'video_sha256':file_hash(job/'output/video.mp4'),
                'project_sha256':file_hash(job/'project.json')})
            pv.save_json(job/'output/verification.json',{'decoded_video':True,'audio_non_silent':True})
            pv.save_json(job/'job.json',{'engine':'studio','status':'completed'})
        with patch.object(self.http.manager,'start',side_effect=worker):
            self.page.locator('#renderButton').click()
            self.page.wait_for_function("state.job?.status==='failed'")
            self.assertIn('HTTP 503',self.page.locator('#reviewBanner').inner_text())
            self.page.goto(self.base+'/?job=alpha',wait_until='networkidle')
            self.assertEqual(self.page.locator('[data-narration="0"]').input_value(),narration)
            self.assertEqual(self.page.locator('#voice').input_value(),'zh-CN-YunxiNeural')
            self.assertEqual(self.page.locator('#format').input_value(),'square')
            self.page.locator('#retryJob').click()
            self.page.wait_for_function("state.job?.status==='completed'")
        self.assertEqual(len(starts),2)
        for _,action,request in starts:
            self.assertEqual(action,'render');self.assertEqual(request['script'],narration)
            self.assertEqual(request['rate'],'+25%');self.assertTrue(request['auto_repair'])
        stored=pv.load_json(self.root/'jobs/alpha/analysis/studio_plan.json')
        self.assertEqual(stored['blocks'][0]['shots'][0]['card_text'],'手工修改后的卡片')
        self.page.wait_for_function("document.querySelector('#videoPlayer').readyState>=2")
        self.page.locator('#videoPlayer').evaluate('(video)=>video.play()')
        self.page.wait_for_function("document.querySelector('#videoPlayer').currentTime>0.1")
        with self.page.expect_download() as downloaded:
            self.page.locator('#downloadLinks a[href$="output/video.mp4"]').click()
        target=self.root/'downloaded.mp4';downloaded.value.save_as(target)
        self.assertEqual(target.read_bytes(),media.read_bytes())
        self.assertEqual(self.errors,[])


if __name__=='__main__':unittest.main()
