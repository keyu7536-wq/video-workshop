"""Exercise first-use recovery with disposable environments and no network."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import venv

import app_config


ROOT = Path(__file__).resolve().parents[1]


class StartupRobustnessTests(unittest.TestCase):
    def test_config_accepts_utf8_bom_written_by_windows_editors(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'app.local.json'
            path.write_text(json.dumps({'name': '中文工作台', 'port': 9180}, ensure_ascii=False),
                encoding='utf-8-sig')
            with patch.dict(os.environ, {'VIDEO_WORKSHOP_CONFIG': str(path)}):
                config = app_config.load_config()
            self.assertEqual(config['name'], '中文工作台')
            self.assertEqual(config['port'], 9180)

    def test_interrupted_environment_and_damaged_stamp_recover_offline(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / '中文 空格启动'
            (root / 'scripts').mkdir(parents=True)
            for name in ('scripts/bootstrap.py', 'studio_console.py'):
                shutil.copyfile(ROOT / name, root / name)
            for name in ('requirements.txt', 'requirements-paper.txt'):
                (root / name).write_text('', encoding='utf-8')
            (root / 'studio_server.py').write_text(
                'import json,sys\nprint(json.dumps(sys.argv[1:]))\n', encoding='utf-8')
            # An interrupted initial creation can leave a working interpreter without pip.
            venv.EnvBuilder(with_pip=False).create(root / '.venv')
            command = [sys.executable, str(root / 'scripts/bootstrap.py'), '--no-browser', '--port', '0']
            environment = {**os.environ, 'PIP_NO_INDEX': '1', 'PIP_DISABLE_PIP_VERSION_CHECK': '1',
                'PYTHONIOENCODING': 'utf-8'}
            for damaged_stamp in (False, True):
                with self.subTest(damaged_stamp=damaged_stamp):
                    if damaged_stamp:
                        (root / '.venv/.video-workshop-dependencies').write_bytes(b'\xff\xfeinvalid')
                    result = subprocess.run(command, cwd=folder, env=environment, capture_output=True,
                        text=True, encoding='utf-8', errors='replace', timeout=90,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout.splitlines()[-1]),
                        ['--no-browser', '--port', '0'])
                    self.assertRegex((root / '.venv/.video-workshop-dependencies').read_text('ascii'),
                        r'^[0-9a-f]{64}$')


if __name__ == '__main__':
    unittest.main()
