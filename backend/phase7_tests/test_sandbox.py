import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from app.execution.sandbox import snapshot

class SandboxTests(unittest.TestCase):
    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); p=root/'a'/'p'; p.mkdir(parents=True)
            (p/'main.py').write_text('print(1)'); (p/'.env').write_text('secret')
            q=root/'b'/'p'; q.mkdir(parents=True); (q/'private').write_text('private')
            with tarfile.open(fileobj=io.BytesIO(snapshot(root,'a','p',lambda x:x=='.env'))) as t:
                self.assertEqual(t.getnames(),['main.py'])
    def test_snapshot_enforces_file_and_total_limits(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = root / "a" / "p"
            project.mkdir(parents=True)
            (project / "large.txt").write_text("12345")
            with self.assertRaises(ValueError):
                snapshot(root, "a", "p", lambda _: False, max_file_size_bytes=4)
            with self.assertRaises(ValueError):
                snapshot(root, "a", "p", lambda _: False, max_total_bytes=4)
    def test_link(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); p=root/'a'/'p'; p.mkdir(parents=True)
            try:
                (p/'link').symlink_to(root)
            except OSError as error:
                if getattr(error, "winerror", None) == 1314:
                    self.skipTest("Creating symlinks requires the Windows developer-mode privilege.")
                raise
            with self.assertRaises(ValueError): snapshot(root,'a','p',lambda x:False)

    @unittest.skipUnless(os.name == "nt", "Windows junction validation applies on Windows.")
    def test_junction(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = root / "a" / "p"
            target = root / "outside"
            project.mkdir(parents=True)
            target.mkdir()
            junction = project / "junction"
            result = subprocess.run(
                ["cmd.exe", "/c", "mklink", "/J", str(junction), str(target)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                self.skipTest("Creating a Windows junction is unavailable in this environment.")
            try:
                with self.assertRaises(ValueError):
                    snapshot(root, "a", "p", lambda _: False)
            finally:
                os.rmdir(junction)
