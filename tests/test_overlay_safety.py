"""Original image content and generated headings must occupy separate regions."""
from pathlib import Path
import importlib.util
import tempfile
import unittest

from PIL import Image, ImageDraw

import make_video
import paper_video as pv
from studio_render import image_heading_text, media_geometry, render_shot, write_subtitles
from studio_display import image_heading_geometry


class OverlaySafetyTests(unittest.TestCase):
    def test_encoded_image_keeps_top_content_below_readable_title_in_three_canvases(self):
        ffmpeg = make_video.ffmpeg_path()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for width, height in ((640, 360), (360, 640), (480, 480)):
                with self.subTest(canvas=(width, height)):
                    work = root / f'{width}x{height}'; work.mkdir()
                    source = Image.new('RGB', (width, height), '#dc2020')
                    draw = ImageDraw.Draw(source)
                    draw.rectangle((0, 0, width - 1, 10), fill='#2040dc')
                    draw.rectangle((0, height - 11, width - 1, height - 1), fill='#20dc40')
                    source.save(work / 'source.png')
                    shot = {'kind':'image', 'file':'source.png', 'duration':.4,
                        'render_duration':.4, 'start':0, 'end':.4,
                        'chapter':'本章内容', 'protect_content':False}
                    settings = {'layout_style':'immersive', 'media_fit':'contain',
                        'title':'保留研究标题','show_sources':False, 'show_disclosure':False, 'minimal_text':True}
                    picture = render_shot(0, shot, work, work, ffmpeg, 30, width, height, settings)
                    font = make_video.find_font(work)
                    write_subtitles(work, work, font, '保留研究标题', [shot], [], .4, width, height, settings)
                    rendered = work / 'headings.mp4'
                    make_video.run([ffmpeg, '-v', 'error', '-y', '-i', str(picture),
                        '-vf', "ass=captions.ass:fontsdir=fonts", '-c:v', 'libx264',
                        '-threads', '1', '-pix_fmt', 'yuv420p', str(rendered)], cwd=work)
                    raw = make_video.run([ffmpeg, '-v', 'error', '-i', str(rendered),
                        '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'])
                    image = Image.frombytes('RGB', (width, height), raw)
                    image.save(work / 'observed.png')
                    pixels = image.load()
                    content = [(x,y) for y in range(height) for x in range(width)
                        if ((pixels[x,y][0] > 130 and pixels[x,y][1] < 95 and pixels[x,y][2] < 95)
                            or (pixels[x,y][2] > 130 and pixels[x,y][0] < 95 and pixels[x,y][1] < 110))]
                    title = [(x,y) for y in range(height//3) for x in range(width)
                        if min(pixels[x,y]) > 180]
                    self.assertGreater(len(title), 20, 'The research title must remain visible')
                    self.assertGreater(min(y for _,y in content), max(y for _,y in title)+2,
                        'Original image content is covered by the generated heading')
                    self.assertEqual(min(y for _,y in content),image_heading_geometry(width,height)['bottom'],
                        'Decoded image placement must match the preview geometry, including YUV pixel alignment')
                    self.assertGreaterEqual(max(x for x,_ in content)-min(x for x,_ in content), width*.88)
                    self.assertTrue(any(pixels[x,y][1] > 130 and pixels[x,y][0] < 95 and pixels[x,y][2] < 110
                                        for y in range(height) for x in range(width)),
                        'The bottom edge of the original image must remain visible')

    def test_heading_band_is_absent_when_no_heading_can_be_drawn(self):
        shot={'kind':'image','chapter':'先讲清：'}
        config={'layout_style':'immersive','title':''}
        for current,settings,index in ((shot,config,0), (shot,{**config,'title':'关闭标题','show_headings':False},0),
                ({**shot,'kind':'video'},{**config,'title':'视频满幅'},0),
                ({**shot,'chapter':'原图','protect_content':True},{**config,'title':'既有保护图'},0),
                ({**shot,'chapter':'流程','diagram':{'title':'自带标题'}},{**config,'title':'生成图'},0)):
            with self.subTest(shot=current,config=settings):
                self.assertEqual(image_heading_text(current,settings,index),'')
        self.assertEqual(image_heading_text({**shot,'chapter':'核心想法：反馈更新'},config,1),'反馈更新')
        self.assertEqual(image_heading_text(shot,{**config,'title':'研究\n标题'},0),'研究 标题')
        with tempfile.TemporaryDirectory() as folder:
            work=Path(folder)
            write_subtitles(work,work,'Arial','关闭标题',[{**shot,'start':0,'end':1,'chapter':'关闭章节'}],[],1,640,360,
                {**config,'show_headings':False,'show_sources':False,'show_disclosure':False})
            self.assertFalse(any(line.startswith('Dialogue:') for line in (work/'captions.ass').read_text('utf-8').splitlines()))

    def test_single_header_row_keeps_title_and_later_topic_without_duplicate_opening_label(self):
        with tempfile.TemporaryDirectory() as folder:
            work=Path(folder)
            shots=[{'kind':'image','start':0,'end':1,'chapter':'开场章节'},
                   {'kind':'image','start':1,'end':2,'chapter':'先讲清：具体方法'}]
            write_subtitles(work,work,'Arial','研究标题',shots,[],2,480,480,
                {'layout_style':'immersive','show_sources':False,'show_disclosure':False})
            text=(work/'captions.ass').read_text('utf-8')
            self.assertIn('研究标题',text);self.assertIn('具体方法',text)
            self.assertNotIn('开场章节',text);self.assertNotIn('先讲清',text)

    def test_wide_figure_on_portrait_does_not_get_narrower_for_header(self):
        width,height=360,640
        source_width,source_height=960,540
        x,y,mw,mh=media_geometry(width,height,{'layout_style':'immersive'},image_heading=True)
        old_scale=min(width/source_width,height/source_height)
        new_scale=min(mw/source_width,mh/source_height)
        self.assertEqual(old_scale,new_scale)
        self.assertGreater(y,0)

    def test_snapshot_preview_keeps_real_shot_index_and_heading_when_changing_layout(self):
        from studio_server import snapshot
        with tempfile.TemporaryDirectory() as folder:
            job=Path(folder)
            pv.save_json(job/'job.json',{'status':'prepared','engine':'studio'})
            pv.save_json(job/'project.json',{'title':'研究片名','layout_style':'editorial',
                'blocks':[{'shots':[{'kind':'image','file':'../outside.png','chapter':'开头'},
                    {'kind':'image','file':'assets/figure.png','chapter':'先讲清：实际方法'}]}]})
            items=snapshot(job)['preview_shots']
            self.assertEqual(len(items),1)
            self.assertEqual(items[0]['shot_index'],1)
            self.assertEqual(items[0]['image_heading'],'实际方法')
            self.assertFalse(items[0]['generated'])

    @unittest.skipUnless(importlib.util.find_spec('playwright'), 'Playwright is not installed')
    def test_browser_preview_geometry_matches_renderer_for_current_canvas_and_safe_modes(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            executable=Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')
            browser=playwright.chromium.launch(headless=True,
                **({'executable_path':str(executable)} if executable.is_file() else {}))
            try:
                page=browser.new_page()
                page.set_content('<input id="layoutStyle" value="immersive">')
                page.evaluate("window.$=id=>document.getElementById(id)")
                page.add_script_tag(path=str(Path(__file__).resolve().parents[1]/'studio/display.js'))
                for width,height in ((320,960),(960,320),(640,360),(360,640),(480,480),(700,700),(1920,1080),(1080,1920)):
                    self.assertEqual(page.evaluate('([w,h])=>imageHeadingGeometry(w,h)',[width,height]),
                        image_heading_geometry(width,height))
                    for protected,heading in ((False,False),(False,True),(True,False)):
                        observed=page.evaluate('([w,h,p,t])=>{previewProtected=p;previewImageHeading=t?"标题":"";return previewBox(w,h)}',
                            [width,height,protected,heading])
                        self.assertEqual(observed,list(media_geometry(width,height,{'layout_style':'immersive'},protected,heading)))
            finally:
                browser.close()


if __name__ == '__main__':
    unittest.main()
