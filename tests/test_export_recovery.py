"""A failed repeated export must retain the previous usable delivery."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import make_video as media
import paper_video as pv
import studio_engine as engine
import studio_server as server
from studio_delivery import export_formats
from studio_revision import file_hash, render_settings_hash
from tests.test_backend_robustness import draft


class ExportRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.job = Path(self.folder.name)
        self.output = self.job / 'output'; self.output.mkdir()
        self.make_video('blue')

    def make_video(self, color):
        media.run([media.ffmpeg_path(), '-v', 'error', '-y', '-f', 'lavfi', '-i',
            f'color=c={color}:size=320x320:rate=30:duration=0.2', '-f', 'lavfi', '-i',
            'sine=frequency=440:duration=0.2', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-shortest', str(self.output / 'video.mp4')])

    def test_encoder_failure_keeps_existing_derivatives_and_manifest(self):
        real_run = media.run
        for fmt, name in (('mov', 'video.mov'), ('webm', 'video.webm'), ('mp3', 'narration.mp3')):
            with self.subTest(format=fmt):
                export_formats(self.job, [fmt])
                target = self.output / name
                before = target.read_bytes()
                manifest = (self.output / 'exports.json').read_bytes()
                def interrupted(command, *args, **kwargs):
                    if command[-1].endswith('.' + fmt) and '-y' in command:
                        Path(command[-1]).write_bytes(b'incomplete derivative')
                        raise RuntimeError('fixture encoder interrupted')
                    return real_run(command, *args, **kwargs)
                with patch.object(media, 'run', side_effect=interrupted):
                    with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                        export_formats(self.job, [fmt])
                self.assertEqual(target.read_bytes(), before)
                self.assertEqual((self.output / 'exports.json').read_bytes(), manifest)
                self.assertEqual(list(self.output.glob('*.part.*')), [])
                export_formats(self.job, [fmt])
                real_run([media.ffmpeg_path(), '-v', 'error', '-i', str(target), '-f', 'null', '-'])

    def test_failed_decode_does_not_commit_bad_derivative(self):
        export_formats(self.job, ['mov'])
        target = self.output / 'video.mov'; before = target.read_bytes()
        self.make_video('red')
        real_run = media.run
        def cannot_decode(command, *args, **kwargs):
            if '-f' in command and command[-2:] == ['null', '-']:
                raise RuntimeError('fixture decode rejected')
            return real_run(command, *args, **kwargs)
        with patch.object(media, 'run', side_effect=cannot_decode):
            with self.assertRaisesRegex(RuntimeError, 'decode rejected'):
                export_formats(self.job, ['mov'])
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list(self.output.glob('*.part.*')), [])

    def test_invalid_bundle_does_not_overwrite_existing_zip(self):
        target = self.output / 'project_bundle.zip'
        with zipfile.ZipFile(target, 'w') as archive:
            archive.writestr('previous.txt', 'previous valid delivery')
        before = target.read_bytes()
        for invalid in ('../outside.png', 'assets/missing.png'):
            with self.subTest(asset=invalid):
                pv.save_json(self.job / 'project.json', {'blocks': [{'shots': [{'file': invalid}]}]})
                with self.assertRaises(ValueError):
                    export_formats(self.job, ['bundle'])
                self.assertEqual(target.read_bytes(), before)
                self.assertEqual(list(self.output.glob('*.part.*')), [])

    def test_new_render_marks_previous_derivatives_stale_until_export_succeeds(self):
        plan = draft()
        (self.job / 'analysis').mkdir()
        pv.save_json(self.job / 'analysis/studio_plan.json', plan)
        pv.save_json(self.job / 'analysis/sources.json', [])
        pv.save_json(self.job / 'request.json', {})
        pv.save_json(self.job / 'project.json', {'blocks': []})
        pv.save_json(self.job / 'job.json', {'engine': 'studio', 'status': 'failed', 'failed_action': 'export'})
        export_formats(self.job, ['mov'])
        previous = (self.output / 'video.mov').read_bytes()
        self.make_video('red')
        pv.save_json(self.output / 'render_receipt.json', {
            'plan_hash': engine.plan_hash(plan), 'settings_hash': render_settings_hash({}),
            'video_sha256': file_hash(self.output / 'video.mp4'),
            'project_sha256': file_hash(self.job / 'project.json')})
        result = server.snapshot(self.job)
        self.assertTrue(result['can_export'])
        self.assertTrue(result['exports'].get('stale'))
        self.assertEqual((self.output / 'video.mov').read_bytes(), previous)
        export_formats(self.job, ['mov'])
        result = server.snapshot(self.job)
        self.assertFalse(result['exports']['stale'])
        self.assertNotEqual((self.output / 'video.mov').read_bytes(), previous)

    def test_caption_changes_require_fresh_vtt_and_bundle_exports(self):
        from studio_delivery import exports_current
        (self.output / 'subtitles.srt').write_text('1\n00:00:00,000 --> 00:00:00,200\nOld text\n', 'utf-8')
        export_formats(self.job, ['vtt'])
        manifest = pv.load_json(self.output / 'exports.json')
        self.assertTrue(exports_current(self.job, manifest))
        (self.output / 'subtitles.srt').write_text('1\n00:00:00,000 --> 00:00:00,200\nNew text\n', 'utf-8')
        self.assertFalse(exports_current(self.job, manifest))


if __name__ == '__main__':
    unittest.main()
