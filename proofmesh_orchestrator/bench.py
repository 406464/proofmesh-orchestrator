# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Local-only project demonstrator and repeatable HTTP smoke test."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import socket
import tempfile
import threading
import time
from urllib.parse import urlsplit

from . import bench_lean
from .bench_board import (BASE, BENCH, MANIFEST, PROJECT, TITLE, Board, Problem, compact,
                          edge_payload, project_plan, submission)
from .transport.http_pool import HttpEndpointClient

UI = Path(__file__).parent / "bench_ui"
STATIC = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/bench.js": ("bench.js", "text/javascript")}


class Handler(BaseHTTPRequestHandler):
    server_version = "EdgeLab/1"
    sys_version = ""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def send_data(self, status, value, mime="application/json", download=False):
        body = value if isinstance(value, bytes) else compact(value).encode("utf8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        if download:
            self.send_header("Content-Disposition", 'attachment; filename="edge-lab-r1.json"')
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self, write):
        try:
            expected = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != expected or self.headers.get("Origin") not in (None, "http://" + expected):
                raise Problem(403, "仅限本机同源访问")
            url = urlsplit(self.path)
            path = url.path
            if not write and path in STATIC:
                name, mime = STATIC[path]
                return self.send_data(200, (UI / name).read_bytes(), mime)
            if write:
                if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
                    raise Problem(415, "请发送 JSON")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise Problem(413, "请求长度无效")
                data = json.loads(self.rfile.read(size).decode("utf8"))
                if not isinstance(data, dict):
                    raise Problem(400, "需要 JSON 对象")
                member = self.headers.get("X-Lab-Member", "")
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,23}", member) or member.lower().startswith("pmt_"):
                    raise Problem(422, "请使用 1–24 位本地昵称，以字母开头，不能使用令牌")
                if any(type(data[k]) is not int for k in ("lease_epoch", "work_version", "expected_epoch", "round", "revision") if k in data):
                    raise Problem(422, "版本和轮次必须是整数")
                reply = self.mutate(path, data, member)
            else:
                reply = self.read_state(path, url.query)
            self.send_data(200, reply, download=path == "/lab/export")
        except Problem as exc:
            self.send_data(exc.code, {"error": exc.message})
        except (ValueError, UnicodeError, RecursionError):
            self.send_data(400, {"error": "请求格式有误"})
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception:
            self.send_data(500, {"error": "本机处理出错，请检查运行目录、Lean 与本地数据库"})

    def read_state(self, path, query):
        board = self.server.board
        if path == "/lab/state":
            data = board.state()
            for item in data["items"]:
                item["samples"] = ([submission(item, "preview", negative=neg) for neg in (False, True)]
                                   if item["positive"] else [])
            return dict(data, lean=self.server.lean, edge=self.server.edge)
        if path == "/lab/export":
            snapshot = board.state()
            return dict(mode="local_only", plan=project_plan(root_only=bool(snapshot["split"])), snapshot=snapshot,
                        lean=self.server.lean, edge=self.server.edge)
        if path == BASE:
            return dict(project_id=PROJECT, title=TITLE, owner_id="local", visibility="private",
                        benches=[dict(bench_id=BENCH, enabled=True, revision=1,
                                      manifest_version=MANIFEST["version"], manifest=MANIFEST)])
        if path == BASE + "/work":
            items = board.state()["items"]
            if query == "claimable=true":
                items = [item for item in items if item["status"] == "open"]
            elif query:
                raise Problem(400, "仅支持 claimable=true")
            return dict(items=items, next_after=None)
        if path.startswith(BASE + "/work/"):
            with board.db() as db:
                return board.work(db, path.removeprefix(BASE + "/work/"))
        if path.startswith(BASE + "/deliveries/"):
            return board.delivery(path.removeprefix(BASE + "/deliveries/"))
        raise Problem(404, "无此接口")

    def mutate(self, path, data, member):
        board = self.server.board
        if path in ("/lab/rounds", "/lab/root-rounds"):
            if set(data) != {"round"}:
                raise Problem(422, "请输入当前轮次")
            return board.new_round(data.get("round"), root_owner=member if path == "/lab/root-rounds" else None)
        if path == "/lab/reviews":
            return board.review(member, data)
        match = re.fullmatch(BASE + r"/work/([a-z0-9-]+)/(claim|release|deliveries)", path)
        if not match:
            raise Problem(404, "无此接口")
        wid, op = match.groups()
        if op == "claim":
            return board.claim(wid, member, data)
        if op == "release":
            return board.release(wid, member, data.get("lease_epoch"))
        if not self.server.lean["available"]:
            raise Problem(503, "未就绪，需本地 Lean 4.36.0")
        return board.submit(wid, member, data)


def edge_check(binary):
    if binary is None:
        return {"ok": None, "detail": "未指定本机 pmev-server，仅使用本地 Lean。"}
    from .bench_edge import check_edge
    return check_edge(binary.resolve(), edge_payload())


@contextmanager
def serve(board, *, port=0, edge=None, lean=None):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as http:
        http.board = board
        http.edge = edge if edge is not None else edge_check(None)
        http.lean = lean if lean is not None else bench_lean.probe()
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}"
        finally:
            http.shutdown()
            thread.join()


def smoke(base):
    """Drive the browser's real HTTP routes; no simulated positive results."""
    http = HttpEndpointClient(base, timeout_secs=50)
    def call(method, path, body=None, status=200):
        res = http.request(method, path, json_body=body, headers={"X-Lab-Member": "Ada"})
        if res.status != status:
            raise RuntimeError(f"{method} {path} HTTP {res.status} (expected {status})")
        return res.json()

    try:
        if call("GET", BASE)["benches"][0]["manifest"] != MANIFEST:
            raise RuntimeError("manifest mismatch")
        leaves = call("GET", BASE + "/work?claimable=true")["items"]
        if [x["node"] for x in leaves] != ["even", "odd"]:
            raise RuntimeError("unexpected initial graph")
        root = BASE + "/work/r1-pair"
        claim = dict(work_version=1, expected_epoch=0)
        call("POST", root+"/claim", claim, 409)
        evidence = []
        for n, node in enumerate(("even", "even", "odd", "pair")):
            path = BASE + "/work/r1-" + node
            work = call("GET", path)
            got = call("POST", path+"/claim", dict(claim, expected_epoch=work["lease_epoch"]))
            body = submission(got, secrets.token_hex(10), negative=n == 0)
            record = call("POST", path+"/deliveries", body)
            again = call("POST", path+"/deliveries", body)
            stored = call("GET", BASE + "/deliveries/" + record["delivery_id"])
            result = record["local_result"]
            if not (record == again == stored and record["signed"] is None
                    and record["verification_status"] == "unverified"
                    and result["passed"] == (n > 0)):
                raise RuntimeError(f"unexpected result for {node}")
            evidence.append(dict(node=node, passed=result["passed"], version=result["version"],
                                 source_sha256=record["source_sha256"]))
        snapshot = call("GET", "/lab/state")
        if len(snapshot["trials"]) != 4 or not all(i["status"] == "passed" for i in snapshot["items"]):
            raise RuntimeError("incomplete run")
        return {"project_id": PROJECT, "verified_by_host": False, "local_trials": evidence,
                "early_claim_http": 409, "idempotent": True, "root_passed": True, "edge": snapshot["edge"]}
    finally:
        http.close()


def main(argv=None):
    p = argparse.ArgumentParser(description="ProofMesh 本机边缘验证试验田")
    p.add_argument("--open", action="store_true", help="open the local board in your browser")
    p.add_argument("--port", type=int, default=8770, help="loopback port; 0 selects a free port")
    p.add_argument("--state", type=Path, default=Path.home()/".proofmesh-edge-lab"/"review-r2")
    p.add_argument("--edge-server", type=Path, help="path to a trusted local pmev-server for the protocol check")
    p.add_argument("--smoke", action="store_true", help="test in a temporary project, then exit")
    opts = p.parse_args(argv)
    if not 0 <= opts.port <= 65535:
        p.error("port must be 0..65535")
    if opts.open and not opts.smoke:
        import webbrowser
        from contextlib import closing
        # A closed TCP port on Windows may wait several seconds before it
        # reports a refusal. Only query an existing listener if bind fails.
        if opts.port:
            url = f"http://127.0.0.1:{opts.port}"
            try:
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", opts.port))
            except OSError:
                try:
                    with closing(HttpEndpointClient(url, timeout_secs=2, max_429_retries=0)) as client:
                        other = client.request("GET", BASE)
                        if other.status == 200 and other.json().get("project_id") == PROJECT:
                            webbrowser.open(url + "/")
                            return 0
                except (ValueError, OSError, AttributeError, RuntimeError):
                    pass
                p.error("端口已被其他服务占用，请使用 --port 指定其他端口")
    lean = bench_lean.probe()
    edge = edge_check(opts.edge_server)
    if opts.smoke:
        if not lean["available"] or edge.get("ok") is False:
            print(compact({"lean": lean, "edge": edge}))
            return 1
        with tempfile.TemporaryDirectory(prefix="edge-lab-") as td:
            with serve(Board(Path(td)), edge=edge, lean=lean) as base:
                print(compact(smoke(base)), flush=True)
        return 0
    with serve(Board(opts.state), port=opts.port, edge=edge, lean=lean) as base:
        print(f"Edge Lab  {base}/   Ctrl+C to stop", flush=True)
        if opts.open:
            webbrowser.open(base + "/")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
