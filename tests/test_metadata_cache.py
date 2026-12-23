import hashlib
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import companion


@unittest.skipUnless(companion.EXE.exists(), "build the Go helper for metadata integration tests")
class MetadataCacheTests(unittest.TestCase):
    def test_reuses_only_matching_valid_metadata_without_network(self):
        digest=hashlib.sha1(b"data").digest()
        info=b"d6:lengthi4e4:name4:test12:piece lengthi4e6:pieces20:"+digest+b"e"
        key=hashlib.sha1(info).hexdigest()
        source="magnet:?xt=urn:btih:"+key
        with tempfile.TemporaryDirectory() as folder, patch.object(companion,"METADATA_CACHE",Path(folder)):
            cached=Path(folder)/(key+".torrent")
            cached.write_bytes(b"d4:info"+info+b"e")
            args,actual=companion.prepare_candidate({"fileUrl":source},folder,0)
            self.assertEqual(actual,key)
            self.assertEqual(args,["-magnet",source,"-torrent",str(Path(folder)/"0.torrent")])
            self.assertEqual(Path(args[-1]).read_bytes(),cached.read_bytes())
            cached.write_bytes(b"corrupt metadata")
            args,actual=companion.prepare_candidate({"fileUrl":source},folder,0)
            self.assertEqual(actual,key)
            self.assertEqual(args,["-magnet",source])
