"""Exercise reference downloads against local, identical-content web seeds."""
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import sys
import threading
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from field_reference import observe, decision_outcome


def run(client, folder, count=2):
    payload = bytes(range(256)) * 256
    files = {"/fixture.bin":payload}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_GET(self):
            body = files.get(self.path)
            if body is None:
                self.send_error(404)
                return
            interval = re.fullmatch(r"bytes=(\d+)-(\d*)",self.headers.get("Range",""))
            if interval:
                start = int(interval[1])
                end = min(int(interval[2]) if interval[2] else len(body)-1,len(body)-1)
                self.send_response(206)
                self.send_header("Content-Range",f"bytes {start}-{end}/{len(body)}")
                body = body[start:end+1]
            else:
                self.send_response(200)
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        url=f"http://127.0.0.1:{server.server_port}"
        seed=(url+"/fixture.bin").encode()
        rows,hashes=[],[]
        for i,size in enumerate((16384,32768,65536,131072,262144)[:count]):
            pieces=b"".join(hashlib.sha1(payload[j:j+size]).digest() for j in range(0,len(payload),size))
            info=(f"d6:lengthi{len(payload)}e4:name11:fixture.bin12:piece lengthi{size}e6:pieces{len(pieces)}:".encode()
                  +pieces+b"e")
            path=f"/{i}.torrent"
            files[path]=b"d4:info"+info+f"8:url-list{len(seed)}:".encode()+seed+b"e"
            # Exercise both supported add paths against the installed client.
            row = {"fileUrl":url+path}
            if i == 0:
                row["_torrent_bytes"] = files[path]
                del files[path]
            rows.append(row)
            hashes.append(hashlib.sha1(info).hexdigest())
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            result=observe(client,rows,hashes,Path(folder)/"reference",complete=True)
            assert all(row["completed_seconds"] is not None for row in result.values())
            expected="same choice, started" if count==1 else "both selected results started"
            assert decision_outcome(hashes[0],hashes[-1],result,False)==expected
            report={"candidates":count,"results":result,"full_completion_fixture":True,
                    "identical_content_bytes":len(payload)}
            print(json.dumps(report,indent=2),flush=True)
            return report
        finally:
            server.shutdown()
            thread.join()

