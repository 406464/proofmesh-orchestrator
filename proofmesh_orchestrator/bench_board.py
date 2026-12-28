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
PLAN = compile_dag(DAG, root_bindings={"even": "EdgeLab.even", "odd": "EdgeLab.odd"})
REVIEWERS = ("Bob", "Cara")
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
    if name != PLAN.root_logical_id:
        return "by decide"
    root = PLAN.replan_steps[0]
    if PLAN.requires_manual_merge or root.target_logical_id != name or not root.glue_proof.strip():
        raise Problem(422, "当前根题需要另行提供合并证明")
    return "by " + root.glue_proof.replace("\n", "\n  ")


def split_template():
    """Server-owned, fixed choices. Never accept free-form code from the browser."""
    return dict(children=list(NODES["pair"].deps), method="and_intro",
                plan_sha256=digest(compact([statement(n) for n in NODES] + [proof("pair")])))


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


def project_plan(*, root_only=False):
    """Export data for a planner. Nothing here sends mutations to a Host."""
    project = dict(project_id=PROJECT, title=TITLE, members=["Ada"], visibility="private")
    steps = [
        dict(method="POST", path="/api/v4/projects", body=project),
        dict(method="PUT", path=f"{BASE}/benches/{BENCH}",
             body=dict(enabled=True, expected_revision=0, manifest=MANIFEST)),
    ]
    # The combined target needs the proof-dependency assembly path on a real
    # Host. Never send it as an independent leaf with unbound references.
    if root_only:
        return dict(project=project, host_v4_preview=steps,
                    root_goal=spec("pair"), automatic_import=False,
                    next="需先在独立项目中审核拆题方案，不向正式 Host 自动建题")
    for name in ("even", "odd"):
        work = dict(work_id=name, bench_id=BENCH, manifest_version=VERSION,
                    kind="theorem_node", title=TITLES[name], spec=spec(name))
        steps.append(dict(method="POST", path=BASE + "/work", body=work))
    return dict(project=project, host_v4_preview=steps,
                graph=dict(module=PLAN.module_name, root=PLAN.root_logical_id,
                           edges=PLAN.logical_edge_count, root_glue=PLAN.replan_steps[0].glue_proof,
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
            CREATE TABLE IF NOT EXISTS split_reviews (
                round_id INTEGER PRIMARY KEY REFERENCES rounds(id),
                owner TEXT NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('new','pending','approved','returned')),
                revision INTEGER NOT NULL DEFAULT 0, proposer TEXT, reviewer TEXT, plan_sha256 TEXT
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

    def seed(self, db, root_owner=None):
        rid = db.execute("INSERT INTO rounds(started) VALUES(?)", (int(self.clock()),)).lastrowid
        if root_owner is not None:
            db.execute("INSERT INTO split_reviews(round_id,owner,phase) VALUES(?,?,'new')", (rid, root_owner))
        names = NODES if root_owner is None else ("pair",)
        db.executemany("INSERT INTO work(id,round_id,node) VALUES(?,?,?)",
                       [(f"r{rid}-{name}", rid, name) for name in names])
        return rid

    @staticmethod
    def split(db, rid):
        row = db.execute("SELECT * FROM split_reviews WHERE round_id=?", (rid,)).fetchone()
        if row is None:
            return None
        return dict(**dict(row), reviewers=list(REVIEWERS), template=split_template())

    def review(self, member, data):
        """Local role rehearsal only. An approved revision materializes both leaves atomically."""
        with self.db(True) as db:
            rid = self.current(db)
            entry = self.split(db, rid)
            if not entry or data.get("round") != rid or data.get("revision") != entry["revision"]:
                raise Problem(409, "轮次或方案版本已变化，请刷新")
            action = data.get("action")
            if action not in ("propose", "approve", "return") or data != dict(
                round=rid, revision=entry["revision"], action=action, template=entry["template"]
            ):
                raise Problem(422, "当前仅允许预设的两叶合取拆题方案")
            digest_now = entry["template"]["plan_sha256"]
            if action == "propose":
                if entry["phase"] not in ("new", "returned"):
                    raise Problem(409, "当前不可重复提案")
                db.execute("""UPDATE split_reviews SET proposer=?, reviewer=NULL, phase='pending',
                              revision=revision+1, plan_sha256=? WHERE round_id=?""", (member,digest_now,rid))
            else:
                if entry["phase"] != "pending" or entry["plan_sha256"] != digest_now:
                    raise Problem(409, "当前没有相符的待审方案")
                if member not in REVIEWERS or member.casefold() == entry["proposer"].casefold():
                    raise Problem(403, "请由提案人以外的演示审核员处理")
                phase = "approved" if action == "approve" else "returned"
                db.execute("UPDATE split_reviews SET reviewer=?, phase=?, revision=revision+1 WHERE round_id=?",
                           (member,phase,rid))
                if phase == "approved":
                    db.executemany("INSERT INTO work(id,round_id,node) VALUES(?,?,?)",
                                   [(f"r{rid}-{n}",rid,n) for n in entry["template"]["children"]])
            return self.split(db, rid)

    def new_round(self, previous, *, root_owner=None):
        with self.db(True) as db:
            if previous != self.current(db):
                raise Problem(409, "轮次已变化，请刷新")
            if db.execute("SELECT 1 FROM work WHERE round_id=? AND expires>?", (previous, self.clock())).fetchone():
                raise Problem(409, "请先交付或释放本轮在途任务")
            return {"round": self.seed(db, root_owner)}

    def work(self, db, wid):
        row = db.execute("SELECT * FROM work WHERE id=?", (wid,)).fetchone()
        if not row or row["round_id"] != self.current(db):
            raise Problem(404, "本轮无此任务")
        n = row["node"]
        complete = {r[0] for r in db.execute("SELECT node FROM work WHERE round_id=? AND passed IS NOT NULL",
                                             (row["round_id"],))}
        pending = set(NODES[n].deps) - complete
        split = self.split(db, row["round_id"])
        waiting = split is not None and split["phase"] != "approved"
        leased = (row["expires"] or 0) > self.clock()
        status = ("passed" if row["passed"] else "blocked" if waiting or pending
                  else "claimed" if leased else "open")
        return dict(project_id=PROJECT, work_id=wid, node=n, title=TITLES[n], work_version=1,
                    lease_epoch=row["epoch"], holder_id=row["holder"] if leased else None,
                    expires_at=row["expires"] if leased else None, bench_id=BENCH, manifest_version=VERSION,
                    kind="theorem_node", spec=spec(n), deps=list(NODES[n].deps), status=status,
                    delivery_id=row["passed"], verification_status="unverified",
                    positive="" if waiting else proof(n), negative="" if waiting else BAD,
                    source=statement(n) if waiting else source(n, proof(n)))

    def state(self):
        with self.db() as db:
            rid = self.current(db)
            split = self.split(db, rid)
            names = ("pair",) if split and split["phase"] != "approved" else NODES
            items = [self.work(db, f"r{rid}-{n}") for n in names]
            trials = [json.loads(row[0]) for row in db.execute(
                "SELECT receipt FROM trials ORDER BY seq DESC LIMIT 50")]
        return dict(project_id=PROJECT, title=TITLE, bench_id=BENCH, manifest_version=VERSION,
                    round=rid, items=items, split=split, trials=trials, server_time=int(self.clock()))

    def claim(self, wid, member, data):
        with self.db(True) as db:
            work = self.work(db, wid)
            if work["status"] != "open" or data != {"work_version": 1, "expected_epoch": work["lease_epoch"]}:
                raise Problem(409, "任务尚未解锁、已被领取或版本已变化")
            if work["node"] != "pair" and self.split(db, self.current(db)):
                other = db.execute("""SELECT w.holder,w.expires,t.member FROM work w LEFT JOIN trials t
                       ON t.delivery=w.passed WHERE w.round_id=? AND w.node NOT IN (?, 'pair')""",
                       (self.current(db), work["node"])).fetchone()
                if other:
                    owner = other["member"] or (other["holder"] if (other["expires"] or 0) > self.clock() else None)
                    if owner and owner.casefold() == member.casefold():
                        raise Problem(409, "协作轮的两道子题须由不同昵称领取")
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
