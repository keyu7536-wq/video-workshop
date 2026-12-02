import asyncio
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import wave
import zipfile
from unittest.mock import patch

import make_video
from studio_delivery import export_formats
from studio_diagrams import _Frames
from studio_render import render_shot


AUDIT_ROOT = Path(__file__).resolve().parents[1] / 'tmp/audit_render'


def feedback_graph():
    return {'title': '', 'note': '', 'nodes': [
        {'id': 'input', 'label': '输入', 'x': .16, 'y': .4},
        {'id': 'model', 'label': '模型', 'x': .5, 'y': .4},
        {'id': 'output', 'label': '输出', 'x': .84, 'y': .4}],
        'edges': [{'id': 'feedback', 'source': 'output', 'target': 'input',
                   'label': '反馈更新', 'via': [[.84, .51], [.16, .51]]}],
        'stages': [{'start': 0, 'active_nodes': [], 'active_edges': ['feedback']}]}


class DiagramLabelRobustnessTests(unittest.TestCase):
    def test_feedback_label_stays_beside_its_path_when_above_is_occupied(self):
        for width, height in ((960, 540), (1080, 1920), (640, 640)):
            with self.subTest(canvas=(width, height)):
                frames = _Frames(feedback_graph(), 1, width, height, None)
                label, _ = frames.edge_labels['feedback']
                # The path is below the nodes; its name must not become a heading
                # over the unrelated middle node merely because the top side is full.
                self.assertGreater(label[1], frames.boxes['model'][3])
                path_y = .51 * height
                self.assertLess(min(abs(label[1] - path_y), abs(label[3] - path_y)),
                                min(width, height) * .025)


class EncodedExportRobustnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AUDIT_ROOT.mkdir(parents=True, exist_ok=True)
        cls.ffmpeg = make_video.ffmpeg_path()

    def test_wav_export_can_be_rebuilt_from_current_video(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
            job = Path(folder); output = job / 'output'; output.mkdir()
            make_video.run([self.ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                'color=blue:s=320x320:d=0.4', '-f', 'lavfi', '-i',
                'sine=frequency=440:duration=0.4', '-c:v', 'libx264', '-pix_fmt',
                'yuv420p', '-c:a', 'aac', '-shortest', str(output / 'video.mp4')])
            files = export_formats(job, ['wav'])
            exported = next(item for item in files if item['name'] == 'WAV 导出')
            wav = job / exported['path']
            self.assertGreater(wav.stat().st_size, 1000)
            make_video.run([self.ffmpeg, '-v', 'error', '-i', str(wav), '-f', 'null', '-'])

    def make_export_video(self, output):
        make_video.run([self.ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i',
            'color=blue:s=320x320:d=0.2', '-f', 'lavfi', '-i',
            'sine=frequency=440:duration=0.2', '-c:v', 'libx264', '-pix_fmt',
            'yuv420p', '-c:a', 'aac', '-shortest', str(output / 'video.mp4')])

    @staticmethod
    def write_wav(path, samples=b''):
        with wave.open(str(path), 'wb') as audio:
            audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(24000)
            audio.writeframes(samples)

    def test_wav_export_recovers_zero_frame_and_corrupt_existing_files(self):
        for kind in ('empty-header', 'broken'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
                job=Path(folder); output=job/'output'; output.mkdir()
                self.make_export_video(output); target=output/'narration.wav'
                if kind=='empty-header':self.write_wav(target)
                else:target.write_bytes(b'interrupted WAV export')
                previous=target.read_bytes()
                files=export_formats(job,['wav'])
                self.assertIn({'name':'WAV 导出','path':'output/narration.wav'},files)
                self.assertNotEqual(target.read_bytes(),previous)
                with wave.open(str(target),'rb') as audio:
                    self.assertGreater(audio.getnframes(),0)
                    self.assertTrue(audio.readframes(audio.getnframes()))

    def test_wav_export_preserves_valid_original_pcm_without_reencoding(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
            job=Path(folder); output=job/'output'; output.mkdir()
            self.make_export_video(output); target=output/'narration.wav'
            self.write_wav(target,b'\x01\x02'*2400); original=target.read_bytes()
            export_formats(job,['wav'])
            self.assertEqual(target.read_bytes(),original)

    def test_failed_wav_rebuild_keeps_previous_bytes_and_cleans_only_its_temporary_file(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
            job=Path(folder); output=job/'output'; output.mkdir()
            self.make_export_video(output); target=output/'narration.wav'
            original=b'previous interrupted export'; target.write_bytes(original)
            unrelated=output/'another-export.part.wav'; unrelated.write_bytes(b'unrelated task')
            actual_run=make_video.run; attempts=[]
            def interrupted(args,**kwargs):
                if '-c:a' in args and 'pcm_s16le' in args:
                    pending=Path(args[-1]); attempts.append(pending)
                    self.write_wav(pending)
                    raise RuntimeError('simulated encoder interruption')
                return actual_run(args,**kwargs)
            with patch('make_video.run',side_effect=interrupted):
                with self.assertRaisesRegex(RuntimeError,'simulated encoder interruption'):
                    export_formats(job,['wav'])
            self.assertEqual(len(attempts),1)
            self.assertNotEqual(attempts[0],target)
            self.assertEqual(target.read_bytes(),original)
            self.assertFalse(attempts[0].exists())
            self.assertEqual(unrelated.read_bytes(),b'unrelated task')

    def test_zero_frame_new_wav_is_rejected_before_replacing_previous_file(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
            job=Path(folder); output=job/'output'; output.mkdir()
            self.make_export_video(output); target=output/'narration.wav'
            original=b'previous interrupted export'; target.write_bytes(original)
            actual_run=make_video.run; attempts=[]
            def empty_output(args,**kwargs):
                if '-c:a' in args and 'pcm_s16le' in args:
                    pending=Path(args[-1]); attempts.append(pending)
                    self.write_wav(pending)
                    return b''
                return actual_run(args,**kwargs)
            with patch('make_video.run',side_effect=empty_output):
                with self.assertRaisesRegex(RuntimeError,'WAV.*音频'):
                    export_formats(job,['wav'])
            self.assertEqual(len(attempts),1)
            self.assertEqual(target.read_bytes(),original)
            self.assertFalse(attempts[0].exists())

    def test_short_source_range_cannot_silently_shorten_the_timeline(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
            job = Path(folder)
            make_video.run([self.ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                'color=blue:s=320x320:r=30:d=0.2', '-c:v', 'libx264', '-pix_fmt',
                'yuv420p', str(job / 'short.mp4')])
            shot = {'kind': 'video', 'file': 'short.mp4', 'in': .1,
                    'duration': .5, 'render_duration': .5}
            with self.assertRaisesRegex(RuntimeError, '实际编码|帧数'):
                render_shot(0, shot, job, job, self.ffmpeg, 30, 320, 320)

    def test_bundle_accepts_relative_paths_from_an_editable_project(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
            job = Path(folder); (job / 'output').mkdir(); (job / 'assets').mkdir()
            (job / 'assets/figure.png').write_bytes(b'fixture')
            config = {'blocks': [{'shots': [{'file': 'assets/figure.png'}]}],
                      'outro': {'file': 'assets/figure.png'}}
            (job / 'project.json').write_text(json.dumps(config), encoding='utf-8')
            export_formats(job, ['bundle'])
            with zipfile.ZipFile(job / 'output/project_bundle.zip') as archive:
                result = json.loads(archive.read('project.json'))
                self.assertEqual(result, config)
                self.assertIn('assets/figure.png', archive.namelist())


class VoiceCacheRobustnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AUDIT_ROOT.mkdir(parents=True, exist_ok=True)
        cls.ffmpeg = make_video.ffmpeg_path()

    def test_corrupt_cached_metadata_is_resynthesized_then_reused(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_ROOT) as folder:
            cache = Path(folder)
            text, voice, rate = '缓存异常', 'zh-CN-XiaoxiaoNeural', '+0%'
            key = hashlib.sha256(json.dumps(['edge-tts-7.3.1', text, voice, rate],
                ensure_ascii=False).encode()).hexdigest()[:24]
            audio = cache / (key + '.mp3'); meta = cache / (key + '.jsonl')
            make_video.run([self.ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                'sine=frequency=440:duration=0.3', str(audio)])
            original_audio = audio.read_bytes()
            meta.write_text('{broken metadata long enough to pass the old size check}', encoding='utf-8')
            events = [{'type': 'WordBoundary', 'offset': 0, 'duration': 2_000_000, 'text': text}]
            class Communicator:
                async def save(self, output, metadata):
                    Path(output).write_bytes(original_audio)
                    Path(metadata).write_text(json.dumps(events[0], ensure_ascii=False), encoding='utf-8')
            with patch('edge_tts.Communicate', return_value=Communicator()) as synthesize:
                pcm, actual, hit = asyncio.run(make_video.make_voice(text, voice, rate, cache, self.ffmpeg))
                self.assertFalse(hit); self.assertTrue(pcm); self.assertEqual(actual, events)
                again, _, hit = asyncio.run(make_video.make_voice(text, voice, rate, cache, self.ffmpeg))
                self.assertTrue(hit); self.assertEqual(again, pcm); synthesize.assert_called_once()


if __name__ == '__main__':
    unittest.main()
