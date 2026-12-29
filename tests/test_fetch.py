"""Integration tests with isolated local Git repositories, no network."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools/phase0"))
import source
from tools.dev import prepare


class Fetch(unittest.TestCase):
    def setUp(self):
        (ROOT / "build").mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "build")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.checkout = base / "checkout"
        # Test fixtures are local repositories only. No global Git configuration changes.
        env = dict(GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="Fixture",
                   GIT_AUTHOR_EMAIL="fixture@example.invalid", GIT_COMMITTER_NAME="Fixture",
                   GIT_COMMITTER_EMAIL="fixture@example.invalid")
        # Clearing and restoring all of os.environ loses empty inherited Git
        # config values in Windows child processes. Only touch fixture keys.
        for key, value in env.items():
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ[key])
            else:
                self.addCleanup(os.environ.pop, key, None)
            os.environ[key] = value
        self.dep = base / "dependency"
        upstream = base / "upstream"
        for path in [self.dep, upstream]:
            (path / "src").mkdir(parents=True)
            source.git(path, "init", "-q", "-b", "main")
            (path / "src/RT64.sln").touch()
            (path / "src/render.cpp").write_text("DispatchRays();\n")
            source.git(path, "add", "src")
            source.git(path, "commit", "-qm", "test fixture")
        source.git(upstream, "submodule", "add", "-q", str(self.dep), "src/test module")
        source.git(upstream, "commit", "-qm", "pin module")
        config = patch.multiple(source, ROOT=base, SRC=self.checkout, UPSTREAM=str(upstream),
                                LOCK=base / "renderer.lock.json")
        config.start()
        self.addCleanup(config.stop)

    def test_complete_existing_and_recheck(self):
        source.git(source.ROOT, "clone", "-q", source.UPSTREAM, str(self.checkout))
        with self.assertRaisesRegex(ValueError, "缺少子模块"):
            source.inventory(self.checkout)
        source.acquire(None)
        pinned = source.inventory(self.checkout)
        self.assertEqual(pinned["submodules"], [
            {"path": "src/test module", "commit": source.git(self.dep, "rev-parse", "HEAD")}])
        source.acquire(pinned)
        self.assertEqual(source.inventory(self.checkout), pinned)
        with self.assertRaisesRegex(ValueError, "不一致"):
            source.acquire({"commit": "f" * 40})

    def test_fresh_clone_and_protect_edits(self):
        source.acquire(None)
        changed = self.checkout / "src/test module/src/render.cpp"
        changed.write_text("local edits")
        with self.assertRaisesRegex(ValueError, "修改"):
            source.acquire(None)
        self.assertEqual(changed.read_text(), "local edits")

    def test_native_crlf_only(self):
        # Model a Windows checkout even when this test runs on Linux.
        src = self.dep / 'src'
        (src / '.gitattributes').write_bytes(b'*.txt text\nwin.txt text eol=crlf\n*.bin -text\n')
        for name in ('native.txt', 'win.txt', 'data.bin'):
            (src / name).write_bytes(b'one\r\ntwo\r\n')
        source.git(self.dep, 'add', 'src')
        with patch.object(prepare.source, 'SRC', self.dep):
            entries = dict(prepare.tracked({'submodules': []}))
        self.assertTrue(entries[Path('src/native.txt')])
        self.assertFalse(entries[Path('src/win.txt')])
        self.assertFalse(entries[Path('src/data.bin')])


if __name__ == "__main__":
    unittest.main()
