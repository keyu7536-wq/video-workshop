"""Real file fixtures for intake encoding, geometry, and bounded reads."""
import hashlib
import io
from email.message import Message
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps
import pymupdf

import studio_engine as engine
from studio_documents import inspect_document


class IntakeRobustnessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.counter = 0

    def job(self):
        self.counter += 1
        job = self.root / f'job{self.counter}'
        (job / 'assets').mkdir(parents=True)
        (job / 'analysis').mkdir()
        return job

    def test_unicode_boms_preserve_text_and_record_detected_encoding(self):
        text = '# 中文记录\n温度为80℃，实验仅为示例。\n'
        for encoding in ('utf-8', 'utf-8-sig', 'utf-16', 'utf-32'):
            with self.subTest(encoding=encoding):
                source = self.root / f'{encoding}.md'
                source.write_text(text, encoding=encoding)
                sources, _ = engine.collect(self.job(), {'files': [str(source)]})
                self.assertEqual(sources[0]['text'], text)
                self.assertTrue(sources[0].get('encoding', '').startswith(encoding.split('-sig')[0]))
        for encoding, bom in (('utf-16-be', b'\xfe\xff'), ('utf-32-be', b'\x00\x00\xfe\xff')):
            with self.subTest(encoding=encoding):
                source = self.root / f'{encoding}.txt'
                source.write_bytes(bom + text.encode(encoding))
                sources, _ = engine.collect(self.job(), {'files': [str(source)]})
                self.assertEqual(sources[0]['text'], text)
                self.assertEqual(sources[0]['encoding'], encoding)

    def test_unknown_or_damaged_encoding_is_actionable_without_replacement_text(self):
        for content in ('中文说明'.encode('gb18030'), b'\xffinvalid\x80', b'\xff\xfeA', b'a\x00b\x00'):
            with self.subTest(content=content):
                source = self.root / 'windows-notes.txt'; source.write_bytes(content)
                job = self.job()
                with self.assertRaisesRegex(ValueError, 'windows-notes.txt.*UTF-8'):
                    engine.collect(job, {'files': [str(source)]})
                self.assertFalse((job / 'analysis/sources.json').exists())

    def test_blank_text_is_not_accepted_as_material(self):
        source = self.root / 'blank.md'; source.write_text('\n \t\n', encoding='utf-8-sig')
        job = self.job()
        with self.assertRaisesRegex(ValueError, 'blank.md.*空白|blank.md.*没有'):
            engine.collect(job, {'files': [str(source)]})
        self.assertFalse((job / 'analysis/sources.json').exists())

    def test_web_article_uses_declared_charset_without_replacement_characters(self):
        text = '中文新闻正文，提供原始信息和具体观察。' * 20
        for content_type, body in (
                ('text/html', ('<meta charset="gb18030"><p>' + text + '</p>').encode('gb18030')),
                ('text/html; charset=gb18030', ('<p>' + text + '</p>').encode('gb18030')),
                ('text/html', ('<p>' + text + '</p>').encode('utf-16'))):
            with self.subTest(content_type=content_type):
                response = io.BytesIO(body); response.headers = Message()
                response.headers['Content-Type'] = content_type
                with patch('studio_research.public_url'), patch('urllib.request.build_opener') as opener:
                    opener.return_value.open.return_value = response
                    path = engine.acquire_link('https://example.org/article', self.job() / 'assets', 1)
                self.assertEqual(path.read_text(encoding='utf-8'), text)

    def test_unknown_web_charset_fails_clearly_without_saving_garbled_material(self):
        for content_type in ('text/html', 'text/html; charset=not-a-real-encoding'):
            with self.subTest(content_type=content_type):
                response = io.BytesIO(b'<p>' + b'\xff' * 100 + b'</p>'); response.headers = Message()
                response.headers['Content-Type'] = content_type
                assets = self.job() / 'assets'
                with patch('studio_research.public_url'), patch('urllib.request.build_opener') as opener:
                    opener.return_value.open.return_value = response
                    with self.assertRaisesRegex(ValueError, '编码.*粘贴'):
                        engine.acquire_link('https://example.org/article', assets, 1)
                self.assertEqual(list(assets.iterdir()), [])

    def test_text_budget_fails_before_processing_later_pdf(self):
        source = self.root / 'large.txt'; source.write_bytes(b'x' * 2_000_001)
        pdf = self.root / 'later.pdf'; pdf.write_bytes(b'not visited')
        with patch('studio_documents.inspect_document') as inspect:
            with self.assertRaisesRegex(ValueError, '200万|2000000'):
                engine.collect(self.job(), {'files': [str(source), str(pdf)]})
            inspect.assert_not_called()

    def test_rotated_image_uses_one_pixel_coordinate_space_and_keeps_original(self):
        source = self.root / 'phone.jpg'
        original = Image.new('RGB', (240, 120), 'red')
        original.paste('blue', (120, 0, 240, 120))
        exif = Image.Exif(); exif[274] = 6
        original.save(source, exif=exif)
        original_bytes = source.read_bytes()
        with Image.open(source) as image:
            expected = ImageOps.exif_transpose(image).convert('RGB')
        sources, previews = engine.collect(self.job(), {'files': [str(source), str(source)]})
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]['source_aliases'], ['s2'])
        target = Path(sources[0]['file'])
        with Image.open(target) as normalized:
            self.assertEqual(normalized.size, (120, 240))
            self.assertNotIn(normalized.getexif().get(274), range(2, 9))
            self.assertEqual(normalized.convert('RGB').tobytes(), expected.tobytes())
        self.assertEqual(previews, [('s1', target)])
        self.assertEqual(Path(sources[0]['original_file']).read_bytes(), original_bytes)
        self.assertEqual(source.read_bytes(), original_bytes)
        self.assertEqual(sources[0]['content_sha256'], hashlib.sha256(target.read_bytes()).hexdigest())

    def test_transparent_image_and_same_named_files_keep_their_content(self):
        image = self.root / 'transparent.png'
        Image.new('RGBA', (20, 30), (20, 40, 60, 77)).save(image)
        paths = [image]
        for name in ('first', 'second'):
            folder = self.root / name; folder.mkdir()
            path = folder / 'same.txt'; path.write_text(name, encoding='utf-8'); paths.append(path)
        sources, _ = engine.collect(self.job(), {'files': [str(path) for path in paths]})
        with Image.open(sources[0]['file']) as result:
            self.assertEqual(result.mode, 'RGBA')
            self.assertEqual(result.getpixel((0, 0)), (20, 40, 60, 77))
        self.assertEqual([item['text'] for item in sources[1:]], ['first', 'second'])
        self.assertEqual([item['name'] for item in sources[1:]], ['same.txt', 'same.txt'])
        self.assertEqual(len({item['id'] for item in sources}), 3)

    def test_rotating_a_transparent_image_keeps_alpha(self):
        source = self.root / 'rotated.png'
        exif = Image.Exif(); exif[274] = 6
        Image.new('RGBA', (20, 30), (20, 40, 60, 77)).save(source, exif=exif)
        sources, _ = engine.collect(self.job(), {'files': [str(source)]})
        with Image.open(sources[0]['file']) as result:
            self.assertEqual(result.size, (30, 20))
            self.assertEqual(result.mode, 'RGBA')
            self.assertEqual(result.getpixel((0, 0)), (20, 40, 60, 77))

    def test_unreadable_pdfs_fail_without_claiming_preview_coverage(self):
        blank = self.root / 'blank.pdf'; locked = self.root / 'locked.pdf'
        with pymupdf.open() as document:
            document.new_page()
            document.save(blank)
            document.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw='owner-fixture', user_pw='reader-fixture')
        for path, message in ((blank, 'OCR'), (locked, 'password')):
            with self.subTest(path=path):
                analysis = self.root / path.stem
                with self.assertRaisesRegex(ValueError, message): inspect_document(path, analysis)
                self.assertFalse(analysis.exists())
        for name, content in (('empty.pdf', b''), ('corrupt.pdf', b'%PDF-1.7\ninvalid')):
            path = self.root / name; path.write_bytes(content)
            analysis = self.root / path.stem
            with self.assertRaises((ValueError, RuntimeError)): inspect_document(path, analysis)
            self.assertFalse(analysis.exists())


if __name__ == '__main__':
    unittest.main()
