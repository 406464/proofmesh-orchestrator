# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""A single local project. No external accounts, promotions or signed receipts."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sqlite3
import time

from . import bench_lean
from .graph import LogicalDag, LogicalNode, compile_dag

PROJECT = "edge-lab-r1"
TITLE = "边缘验证试验田"
BASE = "/api/v4/projects/" + PROJECT
MANIFEST = json.loads((Path(__file__).parent / "bench_ui" / "bench-lean4.json").read_text(encoding="utf8"))
BENCH = MANIFEST["bench_id"]
VERSION = MANIFEST["version"]
LEASE_SECONDS = 300
EVEN = "(1000 : Nat) % 2 = 0"
ODD = "(1001 : Nat) % 2 = 1"
DAG = LogicalDag("EdgeLab.Parity", (
    LogicalNode("even", EVEN),
    LogicalNode("odd", ODD),
    LogicalNode("pair", f"{EVEN} ∧ {ODD}", ("even", "odd"), is_root=True),
), ("Init",))
PLAN = compile_dag(DAG)
NODES = {n.node_id: n for n in DAG.nodes}
TITLES = {"even": "偶数余数", "odd": "奇数余数", "pair": "合并两条结论"}
BAD = "by exact True.intro"


class Problem(Exception):
    def __init__(self, code: int, message: str):
        self.code, self.message = code, message
        super().__init__(message)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(value: str):
    return sha256(value.encode("utf8")).hexdigest()


def statement(name):
    return f"theorem EdgeLab.{name} : {NODES[name].proposition}"


def proof(name):
    return "And.intro EdgeLab.even EdgeLab.odd" if name == "pair" else "by decide"


def source(name, body):
    # Never interpret browser text as Lean. Include only approved dependency terms.
    if body not in (proof(name), BAD):
        raise Problem(422, "仅可使用内置证明")
    deps = [f"{statement(n)} := {proof(n)}" for n in NODES[name].deps]
    return "\n".join(["import Init", *deps, f"{statement(name)} := {body}", ""])


def edge_payload():
    text = source("even", proof("even"))
    request = dict(schema_version=1, request_id="edge-lab-01", project_id=PROJECT,
                   bench_id=BENCH, manifest_version=VERSION, work_id="even", work_version=1,
                   delivery_id="lab-delivery-01", capability="lean4:l1",
                   environment_id="env-v1", content_sha256=digest(text))
    return dict(request=request, source=text, signatures=[statement("even")],
                allowed_imports=["Init"], submitter_member_id="local-member")


def spec(name):
    return dict(imports=["Init"], allowed_imports=["Init"], frozen_statement=statement(name))


def project_plan():
    """Export data for a planner. Nothing here sends mutations to a Host."""
    project = dict(project_id=PROJECT, title=TITLE, members=["Ada"], visibility="private")
    steps = [
        dict(method="POST", path="/api/v4/projects", body=project),
        dict(method="PUT", path=f"{BASE}/benches/{BENCH}",
             body=dict(enabled=True, expected_revision=0, manifest=MANIFEST)),
    ]
    # The combined target needs the proof-dependency assembly path on a real
    # Host. Never send it as an independent leaf with unbound references.
    for name in ("even", "odd"):
        work = dict(work_id=name, bench_id=BENCH, manifest_version=VERSION,
                    kind="theorem_node", title=TITLES[name], spec=spec(name))
        steps.append(dict(method="POST", path=BASE + "/work", body=work))
    return dict(project=project, host_v4_preview=steps,
                graph=dict(module=PLAN.module_name, root=PLAN.root_logical_id,
                           edges=PLAN.logical_edge_count,
                           dependencies={n: list(node.deps) for n, node in NODES.items()}),
                edge_example=edge_payload())


def submission(work, request_id, *, negative=False):
    conf = digest(compact(work["spec"]))
    body = BAD if negative else proof(work["node"])
    return dict(work_version=1, lease_epoch=work["lease_epoch"], request_id=request_id,
                kind="leaf_proof", input_fingerprint="sha256:" + conf,
                config_sha256=conf, evidence_level="observation", content=compact({"proof_body": body}))


class Board:
    def __init__(self, directory: Path, *, verify=bench_lean.verify, clock=time.time):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "local_trials.sqlite3"
        self.verify, self.clock = verify, clock
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS rounds (
                id INTEGER PRIMARY KEY, started INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS work (
                id TEXT PRIMARY KEY, round_id INTEGER NOT NULL REFERENCES rounds(id),
                node TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 0,
                holder TEXT, expires INTEGER, passed TEXT, UNIQUE(round_id,node)
            );
            CREATE TABLE IF NOT EXISTS trials (
                seq INTEGER PRIMARY KEY, delivery TEXT UNIQUE NOT NULL, work_id TEXT NOT NULL REFERENCES work(id),
                member TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                checked INTEGER NOT NULL, successful INTEGER NOT NULL, receipt TEXT NOT NULL,
                UNIQUE(member,request_id)
            );
            """)
        with self.db(write=True) as db:
            if not self.current(db):
                self.seed(db)

    @contextmanager
    def db(self, write=False):
        conn = sqlite3.connect(self.path, timeout=4)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def current(db):
        return db.execute("SELECT max(id) FROM rounds").fetchone()[0]

    def seed(self, db):
        rid = db.execute("INSERT INTO rounds(started) VALUES(?)", (int(self.clock()),)).lastrowid
        db.executemany("INSERT INTO work(id,round_id,node) VALUES(?,?,?)",
                       [(f"r{rid}-{name}", rid, name) for name in NODES])
        return rid

    def new_round(self, previous):
        with self.db(True) as db:
            if previous != self.current(db):
                raise Problem(409, "轮次已变化，请刷新")
            if db.execute("SELECT 1 FROM work WHERE round_id=? AND expires>?", (previous, self.clock())).fetchone():
                raise Problem(409, "请先交付或释放本轮在途任务")
            return {"round": self.seed(db)}

    def work(self, db, wid):
        row = db.execute("SELECT * FROM work WHERE id=?", (wid,)).fetchone()
        if not row or row["round_id"] != self.current(db):
            raise Problem(404, "本轮无此任务")
        n = row["node"]
        pending = {r[0] for r in db.execute("SELECT node FROM work WHERE round_id=? AND passed IS NULL",
                                           (row["round_id"],))}
        leased = (row["expires"] or 0) > self.clock()
        status = ("passed" if row["passed"] else "blocked" if pending.intersection(NODES[n].deps)
                  else "claimed" if leased else "open")
        return dict(project_id=PROJECT, work_id=wid, node=n, title=TITLES[n], work_version=1,
                    lease_epoch=row["epoch"], holder_id=row["holder"] if leased else None,
                    expires_at=row["expires"] if leased else None, bench_id=BENCH, manifest_version=VERSION,
                    kind="theorem_node", spec=spec(n), deps=list(NODES[n].deps), status=status,
                    delivery_id=row["passed"], verification_status="unverified",
                    positive=proof(n), negative=BAD, source=source(n, proof(n)))

    def state(self):
        with self.db() as db:
            rid = self.current(db)
            items = [self.work(db, f"r{rid}-{n}") for n in NODES]
            trials = [json.loads(row[0]) for row in db.execute(
                "SELECT receipt FROM trials ORDER BY seq DESC LIMIT 50")]
        return dict(project_id=PROJECT, title=TITLE, bench_id=BENCH, manifest_version=VERSION,
                    round=rid, items=items, trials=trials, server_time=int(self.clock()))

    def claim(self, wid, member, data):
        with self.db(True) as db:
            work = self.work(db, wid)
            if work["status"] != "open" or data != {"work_version": 1, "expected_epoch": work["lease_epoch"]}:
                raise Problem(409, "任务尚未解锁、已被领取或版本已变化")
            db.execute("UPDATE work SET holder=?, expires=?, epoch=epoch+1 WHERE id=?",
                       (member, int(self.clock()) + LEASE_SECONDS, wid))
            return self.work(db, wid)

    def owned(self, db, wid, member, epoch):
        work = self.work(db, wid)
        if (work["status"], work["holder_id"], work["lease_epoch"]) != ("claimed", member, epoch):
            raise Problem(409, "租约已失效或不属于该成员")
        return work

    def release(self, wid, member, epoch):
        with self.db(True) as db:
            self.owned(db, wid, member, epoch)
            db.execute("UPDATE work SET holder=NULL, expires=NULL WHERE id=?", (wid,))
            return self.work(db, wid)

    def submit(self, wid, member, data):
        req = data.get("request_id")
        if not isinstance(req, str) or not req.isascii() or not req.replace("-", "").isalnum() or len(req) > 64:
            raise Problem(422, "请求编号无效")
        fingerprint = digest(compact([wid, data]))

        def replay(db):
            row = db.execute("SELECT fingerprint,receipt FROM trials WHERE member=? AND request_id=?",
                             (member, req)).fetchone()
            if row and row[0] != fingerprint:
                raise Problem(409, "请求编号已绑定不同内容")
            return json.loads(row[1]) if row else None

        with self.db() as db:
            if cached := replay(db):
                return cached
            work = self.owned(db, wid, member, data.get("lease_epoch"))
            if data == submission(work, req):
                body = proof(work["node"])
            elif data == submission(work, req, negative=True):
                body = BAD
            else:
                raise Problem(422, "题面摘要、交付字段或证明模板不匹配")
        text = source(work["node"], body)
        result = self.verify(text)
        if (result.get("status"), result.get("passed")) not in {("passed", True), ("rejected", False)}:
            raise Problem(503, "Lean 未返回有效编译结果，保留租约，请检查本机环境")
        if result.get("passed") and body == BAD:
            raise Problem(503, "验证器意外接受了反例，已停止记账")
        with self.db(True) as db:
            if cached := replay(db):
                return cached
            self.owned(db, wid, member, data["lease_epoch"])
            did = "trial-" + secrets.token_hex(8)
            now = int(self.clock())
            record = dict(project_id=PROJECT, bench_id=BENCH, manifest_version=VERSION,
                          delivery_id=did, request_id=req, author_id=member, work_id=wid,
                          version=1, work_version=1, lease_epoch=data["lease_epoch"],
                          content_sha256=digest(data["content"]), source_sha256=digest(text),
                          local_result=result, checked_at=now, review_status="pending",
                          verification_status="unverified", signed=None)
            db.execute("""INSERT INTO trials(delivery,work_id,member,request_id,fingerprint,checked,successful,receipt)
                         VALUES(?,?,?,?,?,?,?,?)""",
                       (did,wid,member,req,fingerprint,now,int(result["passed"]),compact(record)))
            db.execute("UPDATE work SET holder=NULL,expires=NULL,passed=? WHERE id=?",
                       (did if result["passed"] else None, wid))
            return record

    def delivery(self, did):
        with self.db() as db:
            row = db.execute("SELECT receipt FROM trials WHERE delivery=?", (did,)).fetchone()
            if not row:
                raise Problem(404, "找不到交付记录")
            return json.loads(row[0])
