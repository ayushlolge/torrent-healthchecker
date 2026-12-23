"""Compare helper acceptance with an isolated client's metadata acceptance."""
import base64
import json
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch
from urllib.error import HTTPError

OUT = Path(__file__).resolve().parent
ROOT = OUT.parent
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(OUT))
from audit_checks import metadata
import live_smoke


def probe(client, folder):
    client.call('app/setPreferences',json=json.dumps({'dht':False,'pex':False,'lsd':False,
                                                     'current_interface_address':'127.0.0.1'}))
    cases = [('valid',metadata()),
             ('both_layouts',metadata(files=[{b'length':4,b'path':[b'data']}])),
             ('negative_file_length',metadata(length=None,files=[{b'length':-4,b'path':[b'negative']},
                                                                 {b'length':8,b'path':[b'positive']}])),
             ('empty_file_path',metadata(length=None,files=[{b'length':4,b'path':[]}]))]
    results = []
    for name, (raw,key) in cases:
        path = OUT/(name+'.torrent')
        path.write_bytes(raw)
        identity = subprocess.run([str(ROOT/'healthchecker.exe'),'-identify','-torrent',str(path)],
                                  capture_output=True,timeout=8)
        merged = subprocess.run([str(ROOT/'healthchecker.exe'),'-merge-metadata'],
                                input=json.dumps({'Hash':key,'Torrents':[base64.b64encode(raw).decode()]}).encode(),
                                capture_output=True,timeout=8)
        http_status = 200
        try:
            response = client.add_metadata(raw,stopped='true',savepath=str(Path(folder)/name))
        except HTTPError as exc:
            http_status = exc.code
            response = exc.read(8192)
        items = []
        for _ in range(12):
            items = json.loads(client.call('torrents/info',hashes=key))
            if items:
                break
            time.sleep(.1)
        results.append({'name':name,'hash':key,'helper_identify_exit':identity.returncode,
                        'helper_merge_exit':merged.returncode,'http_status':http_status,'api_response':response.decode(errors='replace'),
                        'client_accepted':bool(items), 'state':items[0]['state'] if items else None,
                        'downloaded':items[0]['downloaded'] if items else 0})
        print(json.dumps(results[-1]),flush=True)
        if items:
            assert items[0]['downloaded']==0
            client.call('torrents/delete',hashes=key,deleteFiles='false')
            for _ in range(30):
                if not json.loads(client.call('torrents/info',hashes=key)):
                    break
                time.sleep(.1)
    report = {'client_version':client.call('app/version').decode(),'cases':results}
    (OUT/'native-metadata-acceptance.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2),flush=True)
    assert results[0]['client_accepted'], 'Positive control failed'
    return report


if __name__ == '__main__':
    with patch('test_sources.run_client_fixture',side_effect=probe):
        live_smoke.main(source_fixture=True)
