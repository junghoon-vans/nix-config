import hashlib
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("seed-config.sh").resolve()


class SeedConfigTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.source = root / "seed.json"
        self.config_dir = root / ".config" / "karabiner"
        self.config = self.config_dir / "karabiner.json"

    def apply(self, contents):
        self.source.write_bytes(contents)
        digest = hashlib.sha256(contents).hexdigest()
        subprocess.run(["bash", SCRIPT, self.source, self.config_dir, digest], check=True)

    def test_seeds_and_recreates_missing_config(self):
        seed = b'{"profiles": []}'
        self.apply(seed)
        self.assertEqual(self.config.read_bytes(), seed)
        self.assertFalse(self.config.is_symlink())
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.config.unlink()
        self.apply(seed)
        self.assertEqual(self.config.read_bytes(), seed)

    def test_keeps_local_edits_until_seed_contents_change(self):
        old_seed = b'{"profiles": []}'
        new_seed = b'{"profiles": [{"name": "new"}]}'
        local = b'{"profiles": [{"name": "local"}]}'
        self.config_dir.mkdir(parents=True)
        self.config.write_bytes(local)
        self.apply(old_seed)
        self.assertEqual(self.config.read_bytes(), local)
        self.apply(old_seed)
        self.assertEqual(self.config.read_bytes(), local)
        self.apply(new_seed)
        self.assertEqual(self.config.read_bytes(), new_seed)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.config.write_bytes(local)
        self.apply(new_seed)
        self.assertEqual(self.config.read_bytes(), local)

    def test_preserves_existing_dangling_symlink(self):
        self.config_dir.mkdir(parents=True)
        target = Path("missing.json")
        self.config.symlink_to(target)
        self.apply(b'{"profiles": []}')
        self.assertEqual(self.config.readlink(), target)
