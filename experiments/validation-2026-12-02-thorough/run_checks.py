"""Reproduce the validation commands and retain their raw logs and timings."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent


def fingerprints():
    paths = [*ROOT.glob('*.py'), *ROOT.glob('internal/**/*.go'), *ROOT.glob('cmd/**/*.go'),
             *ROOT.glob('plugin/*.py'), ROOT/'go.mod', ROOT/'go.sum']
    return {str(path.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths) if not path.name.startswith('test_') and not path.name.endswith('_test.go')}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=('baseline','stress','fuzz','native','audit','coverage','followup'))
    args = parser.parse_args()
    env = os.environ.copy()
    env['GOCACHE'] = str(ROOT/'.go-cache')
    env['HEALTHCHECK_TRIAL_EVIDENCE'] = str(OUT/'controlled-trials.json')
    tests = {
        'baseline':[
            ('go-environment',['go','env','GOVERSION','GOOS','GOARCH','CGO_ENABLED','CC']),
            ('dependency-integrity',['go','mod','verify']),
            ('build',['go','build','-o','healthchecker.exe','./cmd/healthchecker']),
            ('vet',['go','vet','./...']),
            ('go-suite',['go','test','-json','-count=1','-coverprofile='+str(OUT/'go-coverage.out'),'./...']),
            ('go-function-coverage',['go','tool','cover','-func='+str(OUT/'go-coverage.out')]),
            ('python-suite',[sys.executable,'-B','-m','unittest','discover','-v']),
        ],
        'stress':[
            ('go-repeat',['go','test','-json','-count=5','-shuffle=731291','./...']),
            ('go-race',['go','test','-race','-json','-count=1','./...']),
            ('python-repeat',[sys.executable,'-B',str(OUT/'audit_checks.py'),'repeat']),
        ],
        'fuzz':[
            ('fuzz-magnet',['go','test','-run=^$','-fuzz=^FuzzMagnetIdentity$','-fuzztime=15s','-parallel=2','./internal/magnet']),
            ('fuzz-merge',['go','test','-run=^$','-fuzz=^FuzzCheckedSources$','-fuzztime=15s','-parallel=2','./cmd/healthchecker']),
            ('fuzz-metadata',['go','test','-run=^$','-fuzz=^FuzzMetadataWire$','-fuzztime=15s','-parallel=2','./internal/peercheck']),
        ],
        'native':[
            ('native-metadata-acceptance',[sys.executable,'-B',str(OUT/'native_metadata_probe.py')]),
            ('native-sources',[sys.executable,'-B','live_smoke.py','--source-fixture']),
            ('native-http-completion',[sys.executable,'-B','live_smoke.py','--reference-fixture','--output',str(OUT/'native-http-completion.json')]),
            ('native-tcp-completion',[sys.executable,'-B','live_smoke.py','--peer-completion-fixture','--output',str(OUT/'native-tcp-completion.json')]),
            ('native-seeder',[sys.executable,'-B','live_smoke.py','--peer-fixture']),
            ('native-search',[sys.executable,'-B','live_smoke.py']),
        ],
        'audit':[
            ('adversarial-and-ui',[sys.executable,'-B',str(OUT/'audit_checks.py'),'audit']),
        ],
        'coverage':[
            ('python-line-coverage',[sys.executable,'-B',str(OUT/'audit_checks.py'),'trace']),
        ],
        'followup':[
            ('strict-python',[sys.executable,'-B','-X','dev','-W','error','-m','unittest','discover','-v']),
            ('native-metadata-acceptance',[sys.executable,'-B',str(OUT/'native_metadata_probe.py')]),
        ],
    }
    manifest_path = OUT/'manifest.json'
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {
        'created_at':datetime.now(timezone.utc).isoformat(), 'python':sys.version,
        'platform':platform.platform(), 'production_source_sha256':fingerprints(), 'checks':[]}
    failed = False
    for name, command in tests[args.phase]:
        started = time.monotonic()
        entry = {'name':name,'command':command,'started_at':datetime.now(timezone.utc).isoformat()}
        try:
            result = subprocess.run(command,cwd=ROOT,env=env,capture_output=True,timeout=300)
            entry.update(exit_code=result.returncode)
            stdout, stderr = result.stdout, result.stderr
        except subprocess.TimeoutExpired as exc:
            entry.update(exit_code=None,timeout_seconds=300)
            stdout, stderr = exc.stdout or b'', exc.stderr or b''
        attempt = 1+sum(check['name']==name for check in manifest['checks'])
        log_name = name if attempt == 1 else name+'-attempt'+str(attempt)
        (OUT/(log_name+'.stdout.log')).write_bytes(stdout)
        (OUT/(log_name+'.stderr.log')).write_bytes(stderr)
        entry.update(stdout_log=log_name+'.stdout.log',stderr_log=log_name+'.stderr.log')
        entry.update(seconds=round(time.monotonic()-started,3),finished_at=datetime.now(timezone.utc).isoformat())
        manifest['checks'].append(entry)
        manifest['production_sources_unchanged'] = fingerprints() == manifest['production_source_sha256']
        manifest['helper_sha256'] = hashlib.sha256((ROOT/'healthchecker.exe').read_bytes()).hexdigest()
        manifest['test_source_sha256'] = {str(path.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(path.read_bytes()).hexdigest()
            for path in [*ROOT.glob('test_*.py'),*ROOT.glob('internal/**/*_test.go'),*ROOT.glob('cmd/**/*_test.go'),*OUT.glob('*.py')]}
        manifest_path.write_text(json.dumps(manifest,indent=2)+'\n')
        print(json.dumps(entry),flush=True)
        failed = failed or entry['exit_code'] != 0
    raise SystemExit(failed)


if __name__ == '__main__':
    main()
