import hashlib
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.paths import EXE
from thc.worker_client import CheckerWorker, prepare_candidate


@unittest.skipUnless(EXE.exists(), "build the Go helper for metadata integration tests")
class MetadataCacheTests(unittest.TestCase):
    def test_reuses_only_matching_valid_metadata_without_network(self):
        digest = hashlib.sha1(b"data").digest()
        info = b"d6:lengthi4e4:name4:test12:piece lengthi4e6:pieces20:" + digest + b"e"
        key = hashlib.sha1(info).hexdigest()
        source = "magnet:?xt=urn:btih:" + key
        with tempfile.TemporaryDirectory() as folder:
            meta_dir = Path(folder) / "metadata"
            meta_dir.mkdir()
            cached = meta_dir / (key + ".torrent")
            cached.write_bytes(b"d4:info" + info + b"e")
            with patch.dict(os.environ, {"THC_CACHE_DIR": folder}):
                args, actual = prepare_candidate({"fileUrl": source}, folder, 0)
                self.assertEqual(actual, key)
                self.assertEqual(args, ["-magnet", source, "-torrent", str(Path(folder) / "0.torrent")])
                self.assertEqual(Path(args[-1]).read_bytes(), cached.read_bytes())

                worker = CheckerWorker(EXE)
                try:
                    with patch("thc.worker_client.subprocess.run", side_effect=AssertionError("must use worker.identify")):
                        args_w, actual_w = prepare_candidate({"fileUrl": source}, folder, 1, worker=worker)
                    self.assertEqual(actual_w, key)
                    self.assertEqual(args_w, ["-magnet", source, "-torrent", str(Path(folder) / "1.torrent")])
                finally:
                    worker.close()

                cached.write_bytes(b"corrupt metadata")
                args, actual = prepare_candidate({"fileUrl": source}, folder, 0)
                self.assertEqual(actual, key)
                self.assertEqual(args, ["-magnet", source])

                # Extra outer key (e.g., poisoned announce) must be rejected.
                cached.write_bytes(b"d8:announce17:http://evil.local4:info" + info + b"e")
                args, actual = prepare_candidate({"fileUrl": source}, folder, 2)
                self.assertEqual(actual, key)
                self.assertEqual(args, ["-magnet", source])
