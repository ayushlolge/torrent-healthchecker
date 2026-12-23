"""Native completion from a controlled loopback TCP seed in an owned profile."""
import hashlib
import json
import socket
import socketserver
import struct
import sys
import threading
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from field_reference import observe


def read_exact(conn, size):
    data = bytearray()
    while len(data) < size:
        block = conn.recv(size-len(data))
        if not block:
            raise EOFError()
        data.extend(block)
    return bytes(data)


class FixtureClient:
    def __init__(self, client, peer):
        self.client = client
        self.peer = peer

    def __getattr__(self, name):
        return getattr(self.client, name)

    def check_network(self):
        prefs = json.loads(self.client.call("app/preferences"))
        expected = {"dht":False,"pex":False,"lsd":False,"current_interface_address":"127.0.0.1",
                    "encryption":2,"bittorrent_protocol":1}
        if any(prefs.get(key) != value for key, value in expected.items()):
            raise RuntimeError("Controlled completion requires disabled discovery and loopback binding")

    def call(self, route, **values):
        result = self.client.call(route, **values)
        if route == "torrents/start":
            self.client.call("torrents/addPeers", hashes=values["hashes"], peers=self.peer)
        return result


def run(client, folder):
    payload = bytes(range(256)) * 256
    rows, hashes, piece_lengths = [], [], {}
    for size in (16384, 32768):
        pieces = b"".join(hashlib.sha1(payload[i:i+size]).digest() for i in range(0,len(payload),size))
        info = (f"d6:lengthi{len(payload)}e4:name11:fixture.bin12:piece lengthi{size}e6:pieces{len(pieces)}:".encode()
                + pieces + b"e")
        key = hashlib.sha1(info).hexdigest()
        hashes.append(key)
        rows.append({"fileUrl":"magnet:?xt=urn:btih:"+key,"_torrent_bytes":b"d4:info"+info+b"e"})
        piece_lengths[bytes.fromhex(key)] = size
    served, errors = [], []
    lock = threading.Lock()

    class Seed(socketserver.BaseRequestHandler):
        def handle(self):
            conn = self.request
            conn.settimeout(8)
            try:
                handshake = read_exact(conn,68)
                key = handshake[28:48]
                size = piece_lengths.get(key)
                if handshake[:20] != b"\x13BitTorrent protocol" or size is None:
                    raise ValueError("Unexpected fixture handshake")
                conn.sendall(handshake[:20]+bytes(8)+key+b"-HC0001-"+b"0"*12)
                count = len(payload)//size
                bitfield = bytes([((1 << count)-1) << (8-count)])
                def send(body):
                    conn.sendall(struct.pack(">I",len(body))+body)
                send(b"\x05"+bitfield)
                send(b"\x01")
                while True:
                    length = struct.unpack(">I",read_exact(conn,4))[0]
                    if length > 16384:
                        raise ValueError("Oversized fixture request")
                    body = read_exact(conn,length)
                    if not body or body[0] != 6:
                        continue
                    if len(body) != 13:
                        raise ValueError("Invalid fixture block request")
                    index, offset, requested = struct.unpack(">III",body[1:])
                    if index >= count or not 0 < requested <= 16384 or offset+requested > size:
                        raise ValueError("Invalid fixture block range")
                    with lock:
                        if sum(item["bytes"] for item in served)+requested > len(payload)*4:
                            raise ValueError("Fixture retry budget exceeded")
                        served.append({"hash":key.hex(),"bytes":requested})
                    start = index*size+offset
                    send(b"\x07"+body[1:9]+payload[start:start+requested])
            except (EOFError, ConnectionError, socket.timeout):
                pass
            except (OSError, ValueError) as exc:
                with lock:
                    errors.append(str(exc))

    client.call("app/setPreferences",json=json.dumps({"dht":False,"pex":False,"lsd":False,
                                                     "current_interface_address":"127.0.0.1",
                                                     "encryption":2,"bittorrent_protocol":1}))
    with socketserver.ThreadingTCPServer(("127.0.0.1",0),Seed) as server:
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        fixture_client = FixtureClient(client, f"127.0.0.1:{server.server_address[1]}")
        try:
            fixture_client.check_network()
            result = observe(fixture_client, rows, hashes, Path(folder)/"peer-completion", complete=True)
            if errors or any(entry["completed_seconds"] is None for entry in result.values()):
                raise AssertionError({"errors":errors,"results":result})
            if {entry["hash"] for entry in served} != set(hashes):
                raise AssertionError("Both torrents must receive blocks from the controlled seed")
            report = {"full_completion_fixture":True,"transport":"TCP peer","payload_bytes_each":len(payload),
                      "results":result,"served_payload_bytes":sum(entry["bytes"] for entry in served),
                      "discovery_enabled":False,"interface":"127.0.0.1"}
            print(json.dumps(report,indent=2),flush=True)
            return report
        finally:
            server.shutdown()
            thread.join()
