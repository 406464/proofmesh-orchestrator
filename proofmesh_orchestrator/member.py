# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Isolated, single-identity Edge Lab UI. The browser never receives a Host credential."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import secrets
import threading
from http.server import ThreadingHTTPServer
import webbrowser

from .bench import Handler, UI
from .bench_board import Problem
from .member_round import MemberRound, require
from .transport.http_pool import HttpEndpointClient
from .transport.pm_client import PmHostClient

ASSETS = {"/": ("member.html", "text/html"), "/member.js": ("member.js", "text/javascript"),
          "/member.css": ("member.css", "text/css")}


class SessionHandler(Handler):
    def dispatch(self, write):
        try:
            host = f"127.0.0.1:{self.server.server_port}"
            origin = "http://" + host
            require(self.headers.get("Host") == host and self.headers.get("Origin", origin) == origin,
                    "仅限当前本机站点。", 403)
            if not write and self.path in ASSETS:
                filename, mime = ASSETS[self.path]
                return self.send_data(200, (UI / filename).read_bytes(), mime)
            require(secrets.compare_digest(self.headers.get("X-Lab-Session", "").encode(),
                                           self.server.session.encode()), "请从本机启动页重新进入。", 403)
            if not write and self.path == "/member/state":
                return self.send_data(200, self.server.round.snapshot())
            require(write and self.path == "/member/action", "无此接口。", 404)
            require(self.headers.get_content_type() == "application/json"
                    and self.headers.get("Transfer-Encoding") is None, "需要 JSON。", 415)
            size = int(self.headers.get("Content-Length", "0"))
            require(0 < size <= 1024, "请求长度无效。", 413)
            data = json.loads(self.rfile.read(size).decode("utf8"))
            self.send_data(200, self.server.round.act(data))
        except Problem as exc:
            self.send_data(exc.code, {"error": exc.message})
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except (ValueError, UnicodeError, RecursionError):
            self.send_data(400, {"error": "数据格式无效，请刷新并核对原任务。"})
        except Exception:
            self.send_data(502, {"error": "Host 未确认操作。请刷新原任务，查询原作业，避免重复提交。"})


@contextmanager
def serve_member(board):
    with ThreadingHTTPServer(("127.0.0.1", 0), SessionHandler) as server:
        server.round = board
        server.session = secrets.token_urlsafe(32)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/#{server.session}"
        finally:
            server.shutdown()
            thread.join()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Edge Lab · 独立 Host 成员协作")
    parser.add_argument("--host-port", required=True, type=int, help="已隔离的本机 Host 回环端口")
    parser.add_argument("--task", help="现有 lab_ 任务编号。仅建题的规划员第一次启动时省略")
    parser.add_argument("--model-id", help="Host 已认可的真实模型标识")
    parser.add_argument("--state", type=Path, default=Path.home()/".proofmesh-edge-lab"/"members")
    opts = parser.parse_args(argv)
    if not 0 < opts.host_port < 65536:
        parser.error("请指定有效的回环端口")
    token = os.environ.pop("EDGE_LAB_MEMBER_TOKEN", "")
    if not token or not token.isascii() or not token.isprintable() or token.strip() != token:
        parser.error("请在进程环境变量 EDGE_LAB_MEMBER_TOKEN 中提供隔离测试成员凭据")
    try:
        with closing(HttpEndpointClient(f"http://127.0.0.1:{opts.host_port}",
                                        bearer_token=token, timeout_secs=45)) as http:
            board = MemberRound(PmHostClient(http), opts.state, port=opts.host_port,
                                task_id=opts.task, model_id=opts.model_id)
            board.snapshot()
            with serve_member(board) as url:
                print(f"本轮任务编号 {board.task}。请只分享任务编号。关闭时按 Ctrl+C。", flush=True)
                while True:
                    if not webbrowser.open(url, new=2):
                        print("无法自动打开本机浏览器。请先配置图形桌面。")
                        return 2
                    try:
                        input("按回车重新打开当前成员页。")
                    except EOFError:
                        threading.Event().wait()
    except KeyboardInterrupt:
        return 0
    except Problem as e:
        print(e.message)
    except Exception:
        print("启动失败，请检查隔离 Host、成员权限、任务编号和状态目录。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
