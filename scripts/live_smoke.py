"""Opt-in Windows live smoke test using the installed client and a temporary profile."""
import base64
import hashlib
import secrets
import json
import os
from pathlib import Path
from datetime import datetime, timezone
import shutil
import socket
import subprocess
import sys
import tempfile
import time

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts"), str(_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.paths import EXE, ROOT
from thc.qbt_client import Client
from thc.ranking import add_result
from thc.worker_client import CheckerWorker, close_proc as close, compare_candidates, prepare_candidate, verify_best



def check_local_seed(client, profile):
    # Use a generated single-piece fixture and turn off all discovery in this profile.
    changes = {"dht":False,"pex":False,"lsd":False,"current_interface_address":"127.0.0.1"}
    client.call("app/setPreferences",json=json.dumps(changes))
    prefs = json.loads(client.call("app/preferences"))
    if any(prefs.get(k)!=v for k,v in changes.items()):
        raise RuntimeError("Could not isolate fixture seeder")
    data = bytes(range(256)) * 256 + b"x" * 137
    name = b"fixture.bin"
    (profile / name.decode()).write_bytes(data)
    info = (f"d6:lengthi{len(data)}e4:name11:".encode() + name + b"12:piece lengthi131072e6:pieces20:"
            + hashlib.sha1(data).digest() + b"e")
    torrent = b"d4:info" + info + b"e"
    path = profile / "fixture.torrent"
    path.write_bytes(torrent)
    client.add_metadata(torrent, savepath=str(profile), stopped="false")
    for _ in range(40):
        rows = json.loads(client.call("torrents/info",hashes=hashlib.sha1(info).hexdigest()))
        if rows and rows[0]["state"] in ("stalledUP","uploading","forcedUP"):
            break
        time.sleep(0.25)
    else:
        raise RuntimeError("Temporary fixture did not reach seeding state")
    env = os.environ | {"HEALTHCHECK_FIXTURE_PORT":str(prefs["listen_port"]),
                        "HEALTHCHECK_FIXTURE_TORRENT":str(path),"GOCACHE":str(ROOT / ".go-cache")}
    subprocess.run(["go","test","-count=1","-run","^TestInstalledClientSeed$","-v","./internal/peercheck"],
                   cwd=ROOT,env=env,check=True,timeout=100)


def main(paired=False, field_pair=None, reference_fixture=False, peer_fixture=False, warm_check=False, metadata_case=None,reference_count=2,output=None,network_diagnostic=False,diagnostic_seconds=30,ui_timing_case=None,workflow=None,source_fixture=False,peer_completion_fixture=False,workflow_rate=32768,workflow_warmup=0):
    if output and not (paired or reference_fixture or network_diagnostic or ui_timing_case or peer_completion_fixture):
        raise ValueError("--output requires --paired, --reference-fixture, --network-diagnostic or --ui-timing-case")
    def record(report):
        if output:
            Path(output).write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="qbt-healthcheck-") as tmp:
        profile = Path(tmp)
        config = profile / "qBittorrent" / "config"
        config.mkdir(parents=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        password = secrets.token_urlsafe(32)
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha512",password.encode(),salt,100000)
        verifier = base64.b64encode(salt).decode() + ":" + base64.b64encode(digest).decode()
        (config / "qBittorrent.ini").write_text(
            "[LegalNotice]\nAccepted=true\n[Preferences]\n"
            "WebUI\\Enabled=true\nWebUI\\Address=127.0.0.1\n"
            f"WebUI\\Port={port}\nWebUI\\LocalHostAuth=true\n"
            f"WebUI\\Username=smoketest\nWebUI\\Password_PBKDF2=@ByteArray({verifier})\n"
            "WebUI\\UseUPnP=false\nConnection\\UPnP=false\n", encoding="ascii")
        engines = profile / "qBittorrent" / "data" / "nova3" / "engines"
        engines.mkdir(parents=True)
        shutil.copy(ROOT / "plugin" / "healthchecker.py", engines)
        executable = Path(os.environ["ProgramFiles"]) / "qBittorrent" / "qbittorrent.exe"
        client = Client(port)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        proc = subprocess.Popen([str(executable), f"--profile={profile}", "--no-splash",
                                 f"--webui-port={port}"], startupinfo=startup)
        try:
            for attempt in range(12):
                try:
                    if client.call("auth/login",username="smoketest",password=password).strip() not in (b"",b"Ok."):
                        raise RuntimeError("Temporary profile login failed")
                    print("Installed client", client.call("app/version").decode(),flush=True)
                    break
                except OSError as exc:
                    if attempt in (0, 6, 11):
                        print("Local Web UI",type(exc).__name__,str(exc),flush=True)
                    time.sleep(0.5)
            else:
                log = profile / "qBittorrent/data/logs/qbittorrent.log"
                if log.exists():
                    for line in log.read_text(encoding="utf8",errors="replace").splitlines():
                        if any(term in line.lower() for term in ("web ui","webui","error","listen")) and "password" not in line.lower():
                            print(line,flush=True)
                raise RuntimeError("Isolated Web UI unavailable")
            client.check_network()
            if source_fixture:
                from test_sources import run_client_fixture
                return run_client_fixture(client,profile)
            if workflow:
                from benchmark import time_workflow
                case, policy = workflow
                prefs = json.loads(client.call("app/preferences"))
                settings = {key:prefs.get(key) for key in (
                    "proxy_type", "current_network_interface", "current_interface_address", "i2p_enabled",
                    "dht", "pex", "lsd", "encryption", "bittorrent_protocol", "listen_port",
                    "max_connec", "max_connec_per_torrent", "dl_limit", "up_limit")}
                started_at = datetime.now(timezone.utc).isoformat()
                time.sleep(workflow_warmup)
                if policy == "followup":
                    from benchmark import followup_candidate
                    result = followup_candidate(client, case, profile / "followup", workflow_rate)
                else:
                    result = time_workflow(client, case, policy, profile / "workflow", reference_rate=workflow_rate)
                result["profile_warmup_seconds"] = workflow_warmup
                return dict(result, client_version=client.call("app/version").decode(), network_settings=settings,
                            started_at=started_at, finished_at=datetime.now(timezone.utc).isoformat(),
                            verification_budget={"piece_bytes_per_candidate":4 << 20,
                                "seconds_per_candidate":30, "candidates":2, "total_piece_bytes":8 << 20})
            if peer_completion_fixture:
                from peer_reference_fixture import run
                return record(run(client, profile))
            if ui_timing_case:
                from ui_timing import run_live
                case=json.loads(Path(ui_timing_case).read_text(encoding="utf-8-sig"))
                run_live(client,case,output)
                return
            if network_diagnostic:
                from network_diagnostic import run
                report=run(client,window=diagnostic_seconds)
                record(report)
                print(json.dumps(report,indent=2),flush=True)
                return
            if metadata_case:
                from metadata_probe import probe
                case=json.loads(Path(metadata_case).read_text(encoding="utf-8-sig"))
                bounds={"max_connec":24,"max_connec_per_torrent":8}
                client.call("app/setPreferences",json=json.dumps(bounds))
                prefs=json.loads(client.call("app/preferences"))
                if any(prefs.get(key)!=value for key,value in bounds.items()):
                    raise RuntimeError("Temporary metadata connection limits were not applied")
                def metadata_finished():
                    client.call("app/shutdown")
                    try:
                        proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        proc.wait()
                outcome=probe(client,case,profile,after_metadata=metadata_finished)
                outcome["metadata_connection_limits"]=bounds
                outcome["metadata_client_exit_code"]=proc.returncode
                history=case.setdefault("metadata_probe_history",[])
                previous=case.get("metadata_probe")
                if previous and previous not in history:
                    history.append(previous)
                case["metadata_probe"]=outcome
                history.append(outcome)
                Path(metadata_case).write_text(json.dumps(case,indent=2)+"\n",encoding="utf-8")
                return
            if warm_check:
                import re
                from urllib.request import urlopen
                index="https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/"
                with urlopen(index,timeout=8) as response:
                    listing=response.read(256<<10).decode()
                names=re.findall(r'href="(debian-[0-9.]+-amd64-netinst\.iso\.torrent)"',listing)
                if not names:
                    raise RuntimeError("Official standard installer metadata missing")
                row={"fileName":names[0],"fileUrl":index+names[0]}
                worker=CheckerWorker(EXE)
                try:
                    for run in ("initial","reused"):
                        rows,metrics=compare_candidates([row],client.check_network,worker=worker)
                        try:
                            print(json.dumps({"run":run,"metrics":metrics,
                                "observations":[r.get("report",{"error":r.get("error")}) for r in rows]},indent=2),flush=True)
                        finally:
                            for result in rows:
                                if "process" in result:close(result["process"])
                finally:
                    worker.close()
                return
            if peer_fixture:
                check_local_seed(client,profile)
                return
            if reference_fixture:
                from reference_fixture import run
                record(run(client,profile,reference_count))
                return
            if field_pair:
                from benchmark import measure
                case=json.loads(Path(field_pair).read_text(encoding="utf-8-sig"))
                rows=case["candidates"]
                if len(rows)!=2:
                    raise ValueError("Expected two acceptable public results")
                outcome=measure(client,rows,profile / "field",case.get("small_completion_fixture") is True)
                case.setdefault("ranking_benchmark_history",[]).append(outcome)
                case["ranking_benchmark"]=outcome
                Path(field_pair).write_text(json.dumps(case,indent=2)+"\n",encoding="utf-8")
                print(json.dumps(outcome,indent=2))
                return
            plugins = json.loads(client.call("search/plugins"))
            print("Debian provider present:",any(p["name"]=="healthchecker" for p in plugins),flush=True)
            job = json.loads(client.call("search/start",pattern="netinst",plugins="healthchecker",category="all"))["id"]
            try:
                for _ in range(60):
                    page = json.loads(client.call("search/results",id=job,limit=50))
                    if page["status"] == "Stopped":
                        break
                    time.sleep(0.5)
            finally:
                client.call("search/delete",id=job)
            results = [r for r in page["results"] if r["fileName"].startswith("debian-")
                       and "edu" not in r["fileName"] and "mac" not in r["fileName"]]
            if not results:
                raise RuntimeError("No matching standard Debian installer returned")
            if paired:
                from paired_check import run_pair
                record(run_pair(client,profile,results[0]))
                return
            worker = CheckerWorker(EXE)
            try:
                args, _ = prepare_candidate(results[0], tmp, 0, worker=worker)
                row = worker.start_session(results[0], args)
                if "-torrent" in args:
                    row["_torrent_bytes"] = Path(args[args.index("-torrent")+1]).read_bytes()
                try:
                    print("Sample",row["report"],flush=True)
                    verify_best([row],client.check_network)
                    print("Trial",row.get("trial","No eligible piece"),flush=True)
                    print("Add stopped",add_result(client,row,stopped="true",savepath=str(profile / "downloads")),flush=True)
                    for _ in range(20):
                        added = json.loads(client.call("torrents/info",hashes=row["report"]["hash"]))
                        if added and added[0]["state"] in ("stoppedDL","pausedDL"):
                            print("Client state",added[0]["state"],flush=True)
                            break
                        time.sleep(0.5)
                    else:
                        raise RuntimeError("Selected result did not reach the stopped state")
                finally:
                    if row["process"].poll() is None:
                        close(row["process"])
            finally:
                worker.close()
            check_local_seed(client,profile)
        finally:
            try:
                client.call("app/shutdown")
            except OSError:
                pass
            try:
                proc.wait(8)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait()


def workflow_session(case, session_index):
    """Rotate a saved case without changing its source snapshot."""
    from copy import deepcopy
    from benchmark import WORKFLOW_POLICIES
    if session_index < 0:
        raise ValueError("Session index must be nonnegative")
    prepared = deepcopy(case)
    reversed_order = session_index % 2 == 1
    if reversed_order:
        prepared["candidates"].reverse()
        if "observations" in prepared:
            prepared["observations"].reverse()
    offset = session_index % len(WORKFLOW_POLICIES)
    policies = list(WORKFLOW_POLICIES[offset:] + WORKFLOW_POLICIES[:offset])
    return prepared, policies, reversed_order


def run_workflows(paths, rounds, session_index_start, rate, warmup, output=None, followups=False):
    from benchmark import WORKFLOW_POLICIES, workflow_outcome, workflow_summary
    from field_reference import REFERENCE_WINDOW
    from itertools import combinations
    results = []
    for iteration in range(rounds):
        for index, path in enumerate(paths):
            case = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            session_index = session_index_start + iteration * len(paths) + index
            case, policies, candidate_reversed = workflow_session(case, session_index)
            run = {"started_at":datetime.now(timezone.utc).isoformat(), "case":path, "round":iteration+1, "candidate_order_reversed":candidate_reversed, "order":policies,
                   "session_index":session_index, "case_snapshot":case,
                   "catalog_observation":case.get("catalog_observation"), "acceptance_criteria":case.get("acceptance_criteria")}
            for policy in policies:
                try:
                    run[policy] = main(workflow=(case, policy),workflow_rate=rate,workflow_warmup=warmup)
                except (ValueError, RuntimeError, OSError) as exc:
                    run[policy] = {"outcome":"inconclusive", "reason":str(exc)}
                if output:
                    Path(output).write_text(json.dumps(results + [run],indent=2)+"\n",encoding="utf-8")
            if followups:
                # Persist every strategy decision before any later native probe.
                run["decisions_frozen_at"] = datetime.now(timezone.utc).isoformat()
                if output:
                    Path(output).write_text(json.dumps(results + [run],indent=2)+"\n",encoding="utf-8")
                run["candidate_followups"] = []
                observations = case.get("observations") or []
                for candidate_index, candidate in enumerate(case["candidates"]):
                    obs = observations[candidate_index] if candidate_index < len(observations) and isinstance(observations[candidate_index], dict) else {}
                    key = candidate.get("expected_info_hash") or obs.get("report", {}).get("hash")
                    if not key and candidate["fileUrl"].startswith("magnet:"):
                        with tempfile.TemporaryDirectory() as temporary:
                            _, key = prepare_candidate(candidate, temporary, 0)
                    try:
                        observation = main(workflow=({"candidate":candidate, "hash":key}, "followup"),
                                           workflow_rate=rate, workflow_warmup=warmup)
                    except (ValueError, RuntimeError, OSError) as exc:
                        observation = {"hash":key, "outcome":"inconclusive", "reason":str(exc)}
                    run["candidate_followups"].append(observation)
                    if output:
                        Path(output).write_text(json.dumps(results + [run],indent=2)+"\n",encoding="utf-8")
            run["decision_window_seconds"] = REFERENCE_WINDOW
            run["first_piece_outcome"] = workflow_outcome(run, REFERENCE_WINDOW)
            run["pairwise_first_piece_outcomes"] = {" vs ".join(pair):workflow_outcome(run,REFERENCE_WINDOW,policies=pair)
                                                   for pair in combinations(WORKFLOW_POLICIES,2)}
            run["full_completion_measured"] = case.get("small_completion_fixture") is True
            if run["full_completion_measured"]:
                run["completion_outcome"] = workflow_outcome(run,REFERENCE_WINDOW,"decision_to_completion_seconds")
            results.append(run)
            print(json.dumps(run, indent=2), flush=True)
            if output:
                Path(output).write_text(json.dumps(results,indent=2)+"\n",encoding="utf-8")
                Path(output).with_suffix(".summary.json").write_text(
                    json.dumps(workflow_summary(results),indent=2)+"\n",encoding="utf-8")
                if followups:
                    from benchmark import followup_summary
                    Path(output).with_suffix(".followups.json").write_text(
                        json.dumps(followup_summary(results), indent=2)+"\n", encoding="utf-8")
    print(json.dumps({"workflow_summary":workflow_summary(results)},indent=2),flush=True)
    return results


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paired",action="store_true",help="Compare public Debian discovery with a rate-limited reference download")
    parser.add_argument("--field-pair",help="JSON pair of matched public search results for an isolated reference comparison")
    parser.add_argument("--workflow-pair", nargs="+", help="Time highest-listed, compare-only and verified decisions in separate temporary clients")
    parser.add_argument("--rounds", type=int, choices=range(1,6), default=1)
    parser.add_argument("--session-index", type=int, default=0, help="Starting workflow session index, carried forward across invocations")
    parser.add_argument("--candidate-followups", action="store_true", help="After freezing decisions, independently try each original candidate in a fresh profile")
    parser.add_argument("--reference-fixture",action="store_true",help="Check reference completion on two generated local torrents")
    parser.add_argument("--reference-count",type=int,choices=(1,2,5),default=2,help="Number of equivalent local reference fixtures")
    parser.add_argument("--peer-fixture",action="store_true",help="Verify a generated piece served by the installed client over loopback")
    parser.add_argument("--peer-completion-fixture",action="store_true",help="Complete generated torrents from a controlled local TCP seed")
    parser.add_argument("--source-fixture",action="store_true",help="Check stopped metadata adds retain source hints in both duplicate orders")
    parser.add_argument("--warm-check",action="store_true",help="Compare two metadata-only Debian samples using one retained routing table")
    parser.add_argument("--metadata-case",help="Probe magnet metadata only in an isolated client profile")
    parser.add_argument("--network-diagnostic",action="store_true",help="Compare isolated qBittorrent DHT nodes with payload-free checker lookups")
    parser.add_argument("--diagnostic-seconds",type=int,choices=(30,90),default=30,help="Observation window for the network diagnostic; 90 seconds allows more bootstrap time")
    parser.add_argument("--ui-timing-case",help="Open the actual companion with one or five public candidates for live UI timing in a temporary profile")
    parser.add_argument("--output",help="Save a paired, reference-fixture, network diagnostic or live UI timing result as JSON")
    parser.add_argument("--workflow-rate", type=int, default=32768, help="Reference download bytes per second")
    parser.add_argument("--workflow-warmup", type=float, default=0, help="Seconds to keep each empty isolated client running before the decision")
    args=parser.parse_args()
    if args.session_index < 0:
        parser.error("Session index must be nonnegative")
    if args.workflow_rate <= 0 or not 0 <= args.workflow_warmup <= 60:
        parser.error("Workflow rate must be positive and warm-up must be between zero and 60 seconds")
    if args.workflow_pair:
        run_workflows(args.workflow_pair, args.rounds, args.session_index,
                      args.workflow_rate, args.workflow_warmup, args.output, args.candidate_followups)
    else:
        main(args.paired,args.field_pair,args.reference_fixture,args.peer_fixture,args.warm_check,args.metadata_case,args.reference_count,args.output,args.network_diagnostic,args.diagnostic_seconds,args.ui_timing_case,source_fixture=args.source_fixture,peer_completion_fixture=args.peer_completion_fixture)









