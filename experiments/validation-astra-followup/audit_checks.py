"""Additional contract, boundary, real-widget and repetition checks for Astra."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import threading
import time
import trace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
EXE = ROOT/'healthchecker.exe'


def bencode(value):
    if isinstance(value,int):
        return b'i'+str(value).encode()+b'e'
    if isinstance(value,bytes):
        return str(len(value)).encode()+b':'+value
    if isinstance(value,list):
        return b'l'+b''.join(bencode(item) for item in value)+b'e'
    return b'd'+b''.join(bencode(key)+bencode(item) for key,item in sorted(value.items()))+b'e'


def metadata(**changes):
    info = {b'name':b'fixture.bin',b'length':4,b'piece length':4,b'pieces':hashlib.sha1(b'data').digest()}
    for key,value in changes.items():
        if value is None:
            info.pop(key.encode(),None)
        else:
            info[key.encode()] = value
    raw = bencode(info)
    return bencode({b'info':info}), hashlib.sha1(raw).hexdigest()


class CLIAudit(unittest.TestCase):
    def run_cli(self, args, data=None):
        result = subprocess.run([str(EXE),*args],input=data,capture_output=True,timeout=8)
        self.assertNotIn(b'panic:',result.stderr)
        return result

    def test_100_generated_hex_and_base32_identities(self):
        rng = random.Random(731291)
        for _ in range(50):
            raw = rng.randbytes(20)
            for encoded in (raw.hex().upper(),base64.b32encode(raw).decode().lower()):
                result = self.run_cli(['-identify','-magnet','MAGNET:?'+urlencode({'xt':'URN:btih:'+encoded,'dn':'Test Unicode λ'})])
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(result.stdout.strip().decode(),raw.hex())

    def test_invalid_cli_inputs_and_discovery_bounds(self):
        valid = 'magnet:?xt=urn:btih:'+'12'*20
        requests = [[],['-magnet',''],['-identify','-magnet','magnet:?xt=urn:btmh:1220abcd'],
                    ['-identify','-magnet',valid+'&xt=urn:btih:'+'34'*20],
                    ['-identify','-magnet','magnet:?xt=%ZZ'],
                    ['-magnet',valid,'-timeout','31s'],['-magnet',valid,'-max-peers','257'],
                    ['-magnet',valid,'-timeout','-1s'],['-magnet',valid,'-max-peers','-1']]
        for args in requests:
            with self.subTest(args=args):
                result = self.run_cli(args)
                self.assertNotEqual(result.returncode,0)
                self.assertFalse(result.stdout)

    def test_merge_source_validation_and_boundary_limits(self):
        torrent, key = metadata()
        magnet = 'magnet:?xt=urn:btih:'+key
        source = magnet+'&'+urlencode([('tr','https://tracker.invalid/a'),('tr','https://tracker.invalid/a'),
                    ('tr','file:///bad'),('tr','https://user:pass@tracker.invalid/a'),('tr','https://tracker.invalid/a#fragment'),
                    ('ws','https://seed.invalid/data'),('ws','ftp://seed.invalid/bad')])
        request = {'Hash':key,'Magnets':[source]}
        result = self.run_cli(['-merge-metadata'],json.dumps(request).encode())
        self.assertEqual(result.returncode,0,result.stderr)
        sent = parse_qs(urlsplit(result.stdout.decode()).query)
        self.assertEqual(sent['tr'],['https://tracker.invalid/a'])
        self.assertEqual(sent['ws'],['https://seed.invalid/data'])
        accepted = {'Hash':key,'Magnets':[magnet]*5,'Torrents':[base64.b64encode(torrent).decode()]*5}
        self.assertEqual(self.run_cli(['-merge-metadata'],json.dumps(accepted).encode()).returncode,0)
        oversized = base64.b64encode(b'x'*((2<<20)+1)).decode()
        for rejected in ({}, {'Hash':key}, {'Hash':key,'Magnets':[magnet]*6},
                         {'Hash':key,'Torrents':[base64.b64encode(torrent).decode()]*6},
                         {'Hash':key,'Torrents':[oversized]}, {'Hash':key,'Torrents':['%%%']},
                         {'Hash':'00'*20,'Magnets':[magnet]}):
            with self.subTest(keys=list(rejected)):
                response = self.run_cli(['-merge-metadata'],json.dumps(rejected).encode())
                self.assertNotEqual(response.returncode,0)
                self.assertEqual(response.stdout,b'')
        response = self.run_cli(['-merge-metadata'],b' '*((16<<20)+1))
        self.assertNotEqual(response.returncode,0)
        self.assertEqual(response.stdout,b'')

    def test_private_and_corrupt_metadata_rejected_before_discovery(self):
        private, _ = metadata(private=1)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'bad.torrent'
            for raw in (private,b'',b'not bencode',b'd4:infodee'):
                path.write_bytes(raw)
                result = self.run_cli(['-identify','-torrent',str(path)])
                self.assertNotEqual(result.returncode,0)
                self.assertFalse(result.stdout)

    def test_metadata_rejects_negative_file_lengths(self):
        raw, _ = metadata(length=None,files=[{b'length':-4,b'path':[b'negative']},{b'length':8,b'path':[b'positive']}])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'negative.torrent'
            path.write_bytes(raw)
            result = self.run_cli(['-identify','-torrent',str(path)])
            self.assertNotEqual(result.returncode,0,'negative-length file manifest accepted as valid')

    def test_metadata_rejects_both_single_and_multifile_layouts(self):
        raw, _ = metadata(files=[{b'length':4,b'path':[b'data']}])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'ambiguous.torrent'
            path.write_bytes(raw)
            result = self.run_cli(['-identify','-torrent',str(path)])
            self.assertNotEqual(result.returncode,0,'both length and files accepted')

    def test_metadata_rejects_empty_file_path(self):
        raw, _ = metadata(length=None,files=[{b'length':4,b'path':[]}])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'empty-path.torrent'
            path.write_bytes(raw)
            result = self.run_cli(['-identify','-torrent',str(path)])
            self.assertNotEqual(result.returncode,0,'empty file path accepted')

    def test_worker_rejects_malformed_requests_and_survives(self):
        requests = ['null','[]','{bad','{"id":0,"action":"sample"}',
                    '{"id":1,"action":"unknown"}','{"id":2,"action":"verify","sample":999}',
                    '{"id":3,"action":"sample","magnet":"invalid"}']
        result = self.run_cli(['-worker'],('\n'.join(requests)+'\n').encode())
        self.assertEqual(result.returncode,0,result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(responses),len(requests))
        self.assertTrue(all('error' in response for response in responses))
        oversized = self.run_cli(['-worker'],b'x'*((64<<10)+1)+b'\n')
        self.assertNotEqual(oversized.returncode,0)


class RealWidgetAudit(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        import companion
        from ui_timing import FixtureWorker
        self.root = tk.Tk()
        self.root.withdraw()
        self.window = companion.Window(self.root)
        self.window.worker.close()
        self.window.worker = FixtureWorker()
        self.window.client = Mock()
        self.rows = [dict(fileName=f'Fixture {i}',fileUrl=f'fixture:{i}',fileSize=65536,
                          nbSeeders=10-i,siteUrl='controlled') for i in range(6)]

    def tearDown(self):
        self.window.busy = False
        self.window.quit()

    def wait_idle(self):
        deadline = time.monotonic()+8
        while self.window.busy and time.monotonic()<deadline:
            self.root.update()
            time.sleep(.01)
        self.root.update()
        self.assertFalse(self.window.busy,'GUI action failed to return to idle')

    def test_real_widgets_selection_comparison_verification_and_repeat_guard(self):
        import companion
        window = self.window
        window.render(self.rows)
        for i in range(6):
            window.toggle_selection(str(i))
        self.assertEqual(window.selection_count.get(),'5 / 5 selected')
        self.assertEqual(len(window.table.selection()),5)
        with patch.object(companion,'prepare_candidate',side_effect=lambda row,folder,i: (['-magnet',row['fileUrl']],row['fileUrl'])):
            window.compare()
            self.wait_idle()
        self.assertEqual(len(window.sessions),5)
        self.assertIn('equally supported',window.decision.get())
        window.verify()
        self.wait_idle()
        self.assertIn('Checker received one valid piece',window.decision.get())
        self.assertTrue(window.used)
        metrics = dict(window.metrics)
        window.verify()
        self.assertFalse(window.busy)
        self.assertEqual(metrics,window.metrics)
        self.assertEqual(sum('trial' in row for row in window.sessions),1)
        (OUT/'gui-metrics.json').write_text(json.dumps({'simulated_network':True,'real_tk_widgets':True,
                                                       'metrics':metrics},indent=2)+'\n')

    def test_gui_routing_failure_returns_to_idle(self):
        self.window.render(self.rows[:1])
        self.window.toggle_selection('0')
        self.window.client.check_network.side_effect = ValueError('unsupported fixture route')
        self.window.worker.close = Mock()
        self.window.compare()
        self.wait_idle()
        self.assertIn('unsupported fixture route',self.window.status.get())
        self.assertFalse(self.window.sessions)
        self.window.worker.close.assert_called()

    def test_unknown_provider_count_renders_as_unknown(self):
        self.window.render([dict(self.rows[0],nbSeeders=None)])
        self.assertEqual(self.window.table.set('0','seeds'),'Unknown')


class AuditResult(unittest.TextTestResult):
    def startTest(self, test):
        self.started = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        records.append({'test':test.id(),'seconds':round(time.monotonic()-self.started,4)})


records = []
if __name__ == '__main__':
    if sys.argv[1] == 'trace':
        tracer = trace.Trace(count=True,trace=False,ignoredirs=[sys.base_prefix])
        threading.settrace(tracer.globaltrace)
        def traced_fresh_suite():
            return unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover(str(ROOT)))
        try:
            result = tracer.runfunc(traced_fresh_suite)
        finally:
            threading.settrace(None)
        coverage = tracer.results()
        coverage.counts = {key:count for key,count in coverage.counts.items()
                           if Path(key[0]).is_file() and Path(key[0]).resolve().is_relative_to(ROOT)}
        coverage.write_results(show_missing=True,summary=True,coverdir=str(OUT/'python-line-coverage'))
        raise SystemExit(not result.wasSuccessful())
    if sys.argv[1] == 'repeat':
        outcomes = []
        for iteration in range(10):
            started = time.monotonic()
            suite = unittest.defaultTestLoader.discover(str(ROOT))
            result = unittest.TextTestRunner(verbosity=1).run(suite)
            outcomes.append({'iteration':iteration+1,'tests':result.testsRun,'failures':len(result.failures),
                             'errors':len(result.errors),'skips':len(result.skipped),
                             'seconds':round(time.monotonic()-started,3)})
        (OUT/'python-repeat.json').write_text(json.dumps(outcomes,indent=2)+'\n')
        tracer = trace.Trace(count=True,trace=False,ignoredirs=[sys.base_prefix])
        threading.settrace(tracer.globaltrace)
        def traced_suite():
            return unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover(str(ROOT)))
        try:
            result = tracer.runfunc(traced_suite)
        finally:
            threading.settrace(None)
        coverage = tracer.results()
        coverage.counts = {key:count for key,count in coverage.counts.items()
                           if Path(key[0]).is_file() and Path(key[0]).resolve().is_relative_to(ROOT)}
        coverage.write_results(show_missing=True,summary=True,coverdir=str(OUT/'python-line-coverage'))
        raise SystemExit(any(row['failures'] or row['errors'] for row in outcomes) or not result.wasSuccessful())
    result = unittest.TextTestRunner(verbosity=2,resultclass=AuditResult).run(
        unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    (OUT/'audit-results.json').write_text(json.dumps({'tests':result.testsRun,'records':records,
        'failures':[{'test':test.id(),'traceback':message} for test,message in result.failures],
        'errors':[{'test':test.id(),'traceback':message} for test,message in result.errors]},indent=2)+'\n')
    raise SystemExit(not result.wasSuccessful())
