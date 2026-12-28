# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""One authenticated Host identity per local process. No business writes on page load."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from pathlib import Path

from .bench_board import BAD, DAG, NODES, Problem, compact, compile_dag, proof
from .transport.pm_client import PmHostClient, ProposalReviewPending, ProposalVerificationPending

LEAVES = ("even", "odd")
ROOT = "pair"
MODULE = "EdgeLab.Parity"
TASK = re.compile(r"lab_[a-f0-9]{12}")


def positive(n):
    return type(n) is int and n > 0


def require(condition, explanation="站内记录与本轮方案不一致，已停止写入。", code=409):
    if not condition:
        raise Problem(code, explanation)


def fingerprint(data):
    return hashlib.sha256(compact(data).encode()).hexdigest()


def member(value):
    require(isinstance(value, str) and value.strip() and value == value.strip(),
            "缺少可辨认的站内成员身份。", 403)
    return value.casefold()


def job_state(job):
    if job.get("pending") is True and job.get("status") in ("QUEUED", "RUNNING", "PENDING"):
        return "pending"
    if job.get("pending") is not False:
        return "unknown"
    result = job.get("result")
    if not isinstance(result, dict) or result.get("retryable") is True:
        return "fault"
    if (job.get("status") == "DONE" and result.get("ok") is True
            and result.get("trusted") is True and result.get("verified") is True
            and ((job.get("operation") == "propose_replan" and result.get("outcome") == "passed")
                 or (job.get("operation") == "submit_proof" and result.get("status") == "VERIFIED"
                     and result.get("outcome", "passed") == "passed"))):
        return "passed"
    if (job.get("status") == "DONE" and result.get("ok") is False and result.get("trusted") is True and
            (result.get("execution_class") == "PROOF_REJECTED" or
             result.get("error_code") in ("COMPILE_ERROR", "PROOF_REJECTED") or
             result.get("failure_class") == "proof_rejected")):
        return "rejected"
    return "fault"


def proof_quota(job):
    """Only a complete Host opt-in contract enables a write. Ignore remote commands."""
    if (job_state(job) != "pending" or job.get("operation") != "submit_proof"
            or job.get("verifier_accepted") is not True or job.get("verification_locked") is not True):
        return "unknown"
    if job.get("quota_released_early") is True and job.get("quota_occupied") is False:
        return "returned"
    if job.get("quota_occupied") is not True or job.get("quota_released_early") is not False:
        return "unknown"
    if job.get("can_release_after_submit") is True and job.get("release_action") == {
        "tool": "manage_lease", "arguments": {"action": "release_after_submit", "job_id": job.get("job_id")}
    }:
        return "available"
    return "waiting"


class MemberRound:
    """Fixed parity DAG. The Host decides ownership, permissions, leases and settlement."""

    def __init__(self, client: PmHostClient, directory: Path, *, port: int,
                 task_id=None, model_id=None):
        require(type(port) is int and 1 <= port <= 65535, "Host 端口无效。", 422)
        self.client, self.model_id = client, model_id
        self.lock = threading.Lock()
        self.task = task_id or "lab_" + secrets.token_hex(6)
        require(bool(TASK.fullmatch(self.task)), "仅支持本研究台生成的任务号。", 422)
        auth = client.whoami()
        self.me = member(auth.get("member_id"))
        self.ids = {name: self.task + "_" + name for name in (*LEAVES, ROOT)}
        step = compile_dag(DAG, root_bindings={k: self.ids[k] for k in LEAVES}).replan_steps[0]
        self.glue = "by " + step.glue_proof
        self.children = [dict(node_id=self.ids[k], statement=NODES[k].proposition) for k in LEAVES]
        directory.mkdir(parents=True, exist_ok=True)
        self.file = directory / (fingerprint([port, self.task, self.me]) + ".json")
        if task_id is None:
            require(not self.file.exists())
            self.record = {"create": "new"}
            self._save()
        elif self.file.exists():
            self.record = json.loads(self.file.read_text(encoding="utf8"))
        else:
            self.record = {}
        self.notice = ""
        self.proposal = None

    def _save(self):
        # Only task-local operation handles, never the Host bearer, identity or proof body.
        tmp = self.file.with_suffix("." + secrets.token_hex(8) + ".tmp")
        with tmp.open("x", encoding="utf-8") as f:
            f.write(compact(self.record))
        tmp.replace(self.file)

    def _identity(self):
        auth = self.client.whoami()
        require(auth.get("ok") is True and member(auth.get("member_id")) == self.me,
                "站内身份发生变化，请重新登录。", 403)
        roles = auth.get("roles")
        require(isinstance(roles, list) and "admin" not in roles
                and ("prover" in roles or "planner" in roles),
                "请使用独立的成员或规划员身份。", 403)
        self.planner = "planner" in roles and auth.get("planner_can_approve_replan") is True

    def _read_task(self):
        task = self.client.get_task_etag_cached(self.task)
        require(task.get("task_id") == self.task and task.get("module_name") == MODULE
                and task.get("backend") == "lean" and task.get("imports") == ["Init"]
                and task.get("frozen_statement") == NODES[ROOT].proposition
                and not task.get("shared_prelude") and not task.get("pruned_nodes_count"))
        owner = member(task.get("owner_planner"))
        self.owner = owner == self.me
        require(not self.owner or self.planner, "该成员没有本轮审批权限。", 403)
        raw = task.get("nodes")
        require(isinstance(raw, list) and len(raw) in (1, 3))
        by_id = {row["node_id"]: row for row in raw}
        self.nodes = {k: by_id[v] for k, v in self.ids.items() if v in by_id}
        require(ROOT in self.nodes and len(self.nodes) == len(raw))
        for key, row in self.nodes.items():
            parent = self.ids[ROOT] if key != ROOT else None
            require(row.get("statement") == NODES[key].proposition and row.get("parent_node_id") == parent
                    and not row.get("has_active_shared_children") and not row.get("depends_on")
                    and row.get("imports") in ([], ["Init"]) and positive(row.get("version")))
        self.ready = (task.get("status") == "ACTIVE" and task.get("dispatch_enabled") is True)
        self.clock = task.get("server_time")
        raw = self.client.list_proposals(self.task)["proposals"]
        relevant = [p for p in raw if p.get("status") in ("PENDING", "APPROVED")]
        require(len(relevant) <= 1, "发现多份有效拆题提案，请先在 Host 上复核。")
        self.proposal = relevant[0] if relevant else None
        self.phase = "rejected" if any(p.get("status") == "REJECTED" for p in raw) else "open"
        self.version = self.nodes[ROOT]["version"]
        if not self.proposal:
            require(len(self.nodes) == 1 and self.nodes[ROOT]["status"] == "OPEN")
            return
        p = self.proposal
        require(p.get("task_id") == self.task and p.get("target_node_id") == self.ids[ROOT]
                and p.get("glue_proof") == self.glue and not p.get("glue_helpers")
                and not p.get("keep_children") and not p.get("shared_child_ids")
                and len(p.get("child_specs", ())) == 2 and positive(p.get("target_version")))
        author = member(p.get("proposer_member"))
        require(author != owner and self.me in (author, owner),
                "需由不同成员提案与审核，仅限本轮两名参与者。", 403)
        for spec, expected in zip(p["child_specs"], self.children):
            require(all(spec.get(k) == v for k, v in expected.items())
                    and not spec.get("depends_on") and spec.get("imports", []) in ([], ["Init"], None)
                    and not any(spec.get(k) for k in ("min_tier", "preferred_tier", "hypothesis_changes",
                                                      "hole_name", "planner_guidance"))
                    and spec.get("difficulty", "normal") == "normal")
        if p["status"] == "PENDING":
            require(len(self.nodes) == 1 and self.nodes[ROOT]["status"] == "OPEN"
                    and self.version == p["target_version"])
            self.phase = "pending"
        else:
            require(len(self.nodes) == 3 and member(p.get("reviewed_by")) == owner
                    and self.nodes[ROOT]["status"] in ("DECOMPOSED", "VERIFIED"))
            self.phase = "approved"
            if task.get("status") in ("PREFLIGHT_PASSED", "MERGED"):
                require(all(self.nodes[k]["status"] == "VERIFIED" for k in LEAVES))
                self.phase = "merged" if task["status"] == "MERGED" else "preflight"
            elif task.get("status") not in ("ACTIVE", "MERGING"):
                self.phase = "blocked"

    def _items(self):
        items = []
        for name in (ROOT, *LEAVES):
            node = self.nodes.get(name, {})
            status = node.get("status", "MISSING")
            require(status in {"OPEN", "LEASED", "VERIFYING", "DECOMPOSED", "VERIFIED", "MISSING", "NEEDS_REPLAN"})
            holder = "none"
            if status == "LEASED":
                holder = "me" if node.get("draft_lease_matches") is True else "other"
            items.append(dict(node=name, statement=NODES[name].proposition, status=status,
                              holder=holder, epoch=node.get("lease_epoch"),
                              quota=self.record.get(name, {}).get("quota", "unknown"),
                              job=self.record.get(name, {}).get("job", "none")))
        return items

    def snapshot(self):
        with self.lock:
            return self._snapshot()

    def _snapshot(self):
        self._identity()
        self.nodes = {}
        self.proposal = None
        if self.record.get("create") == "new":
            require(self.planner, "请由获授权的规划员创建任务。", 403)
            self.owner = True
            self.phase = "new"
            actions = ["create"]
        else:
            self._read_task()
            actions = self._actions()
        actor = "planner" if self.owner else "proposer"
        items = self._items()
        # Include the proposed version, lease generations and local submit handle.
        # Time is excluded so reads alone do not invalidate a confirmation.
        revision = int(fingerprint([self.task, actor, self.phase, self.proposal, self.record, items,
                                    actions, [n["version"] for n in self.nodes.values()]])[:13], 16)
        return dict(task_id=self.task, actor=actor, phase=self.phase, revision=revision, actions=actions,
                    items=items, glue_proof=self.glue, notice=self.notice)

    def _actions(self):
        if self.phase in ("open", "rejected"):
            if self.owner or not self.ready:
                return []
            ref = self.record.get(ROOT, {})
            if ref.get("job") in ("pending", "unknown", "fault"):
                self.phase = "verifying"
                return ["reconcile"] if ref.get("id") else []
            return ["propose"]
        if self.phase == "pending":
            return ["approve", "reject"] if self.owner and self.ready else []
        key = "odd" if self.owner else "even"
        ref = self.record.get(key, {})
        if ref.get("job") in ("pending", "unknown", "fault"):
            node = self.nodes.get(key, {})
            if (ref.get("job") == "pending" and ref.get("quota") == "available"
                    and node.get("status") == "VERIFYING" and self.phase == "approved"
                    and node.get("version") == ref.get("version")
                    # VERIFYING redacts lease_epoch in the public task view.
                    # The private job read rechecks the full binding before the write.
                    and (node.get("lease_epoch") is None or (
                        positive(node.get("lease_epoch")) and node["lease_epoch"] == ref.get("epoch")))
                    and ref.get("id")):
                return ["reconcile", "return_quota"]
            return ["reconcile"]
        if self.phase != "approved" or not self.ready:
            return []
        n = self.nodes[key]
        if n.get("dispatch_paused"):
            return []
        if n["status"] == "OPEN" and ref.get("job") != "passed":
            return ["claim_" + key]
        if not (n["status"] == "LEASED" and n.get("draft_lease_matches") is True
                and positive(n.get("lease_epoch")) and n["lease_epoch"] == ref.get("epoch")
                and n["version"] == ref.get("version") and isinstance(self.clock, (int, float))
                and (n.get("lease_expires_at") or 0) > self.clock):
            return []
        if ref.get("job") == "rejected":
            return ["release_" + key]
        if ref.get("job") == "none":
            return ["submit_" + key, "fail_" + key]
        return []

    def act(self, data):
        with self.lock:
            require(isinstance(data, dict) and isinstance(data.get("action"), str)
                    and type(data.get("revision")) is int, "请求格式有误。", 422)
            op = data["action"]
            review = op in ("approve", "reject")
            confirmed_action = review or op == "return_quota"
            keys = {"action", "revision"} | ({"confirm"} if confirmed_action else set())
            require(set(data) == keys and (not confirmed_action or data.get("confirm") is True),
                    "审批与提前归还名额需明确确认。", 422)
            view = self._snapshot()
            require(data["revision"] == view["revision"], "状态已改变，请刷新后重新确认。")
            require(op in view["actions"], "当前身份或任务状态不允许这项操作。", 403)
            self.notice = ""
            if op == "create":
                self.record["create"] = "sent"
                self._save()
                result = self.client.create_root_task(
                    task_id=self.task, root_node_id=self.ids[ROOT], module_name=MODULE,
                    frozen_statement=NODES[ROOT].proposition, imports=["Init"], allowed_imports=["Init"])
                require(result.get("task_id") == self.task and member(result.get("owner_planner")) == self.me)
            elif op == "propose":
                self._propose()
            elif review:
                try:
                    self.client.review_replan_proposal_rest(task_id=self.task,
                        proposal_id=self.proposal["proposal_id"], decision=op,
                        review_note="Checked the two parity statements." if op == "approve"
                        else "Please review the proposed split again.")
                except ProposalReviewPending:
                    self.notice = "审批尚待核验。先刷新，若仍待审请核对原提案，再明确确认。"
            elif op == "return_quota":
                self._return_quota()
            elif op == "reconcile":
                self._reconcile()
            else:
                verb, key = op.split("_")
                self._leaf(verb, key)
            self._save()
            return self._snapshot()

    def _propose(self):
        try:
            reply = self.client.propose_split(node_id=self.ids[ROOT], child_specs=self.children,
                glue_proof=self.glue, rationale="Combine the two independent parity proofs.")
            require(reply.get("task_id") == self.task and reply.get("status") == "PENDING"
                    and reply.get("target_version") == self.version)
            self.record.pop(ROOT, None)
        except ProposalVerificationPending as e:
            require(e.target_version == self.version)
            self.record[ROOT] = dict(id=e.job_id, job="pending", version=self.version)
            self.notice = "拆题尚未落地，请查询合并证明的核验结果。"

    def _leaf(self, verb, key):
        n = self.nodes[key]
        if verb == "claim":
            claim = self.client.claim_node(self.ids[key], model_id=self.model_id)
            require(claim.get("task_id") == self.task and claim.get("node_id") == self.ids[key]
                    and claim.get("status") == "LEASED" and positive(claim.get("lease_epoch"))
                    and claim["version"] == n["version"] and claim["statement"] == n["statement"])
            self.record[key] = dict(epoch=claim["lease_epoch"], version=claim["version"], job="none")
            return
        ref = self.record[key]
        if verb == "release":
            self.client.call_mcp_tool("save_checkpoint", dict(node_id=self.ids[key],
                lease_epoch=ref["epoch"], release=True, submission_id=secrets.token_hex(16)))
            self.notice = "已请求释放，重新领取请以站内状态及冷却期为准。"
            return
        ref.update(job="unknown", submission=secrets.token_hex(16), negative=verb == "fail")
        self._save()  # Commit the reconciliation key before a possibly ambiguous POST.
        reply = self.client.submit_final(**self._binding(key), proof_body=BAD if ref["negative"] else proof(key))
        self._record_job(key, reply)

    def _binding(self, key):
        ref = self.record[key]
        return dict(node_id=self.ids[key], lease_epoch=ref["epoch"], submission_id=ref["submission"])

    def _record_job(self, key, job):
        ref = self.record[key]
        require(job.get("operation") == "submit_proof" and all(
            job.get(k) == v and type(job.get(k)) is type(v) for k, v in self._binding(key).items()))
        if job.get("status") in ("NOT_FOUND", "not_found"):
            self.notice = "原提交号暂未查到，保留编号并停止再次提交。"
            return
        require(positive(job.get("node_version")) and job["node_version"] == ref["version"]
                and isinstance(job.get("job_id"), str)
                and job["job_id"] and job["job_id"] == ref.get("id", job["job_id"]))
        outcome = job_state(job)
        require(not (outcome == "passed" and ref["negative"]), "反例意外通过，已停止操作。")
        if outcome == "passed":
            result = job["result"]
            require(result.get("node_id") == self.ids[key] and result.get("task_id") == self.task
                    and result.get("lease_epoch") == ref["epoch"] and result.get("version") == ref["version"])
        ref.update(id=job["job_id"], job=outcome, quota=proof_quota(job))
        self.notice = {"pending": "已登记作业，请查询受理和核验状态。", "passed": "该叶已通过，根题以 Host 合并状态为准。",
                       "rejected": "证明被拒。若本站仍保留原租约，先释放再重新领取。",
                       "fault": "环境或核验异常，请先核对原作业。", "unknown": "结果未确定，仅可查询原作业。"}[outcome]

        if outcome == "pending":
            self.notice = {
                "available": "证明已受理。可继续等待，也可提前归还名额。原题仍由 Host 锁定。",
                "waiting": "验证中，当前仍占用名额。结案后由 Host 处理。",
                "returned": "名额已归还，原题仍在验证。请查询原作业。",
            }.get(ref["quota"], self.notice)

    def _return_quota(self):
        key = "odd" if self.owner else "even"
        ref = self.record[key]
        # Recheck the exact job, ownership, version and generation at confirmation.
        # Persist a read-only state first so an interrupted POST cannot be retried by refresh.
        ref["quota"] = "unknown"
        self._save()
        self._record_job(key, self.client.get_verification_job(ref["id"]))
        if ref["quota"] != "available":
            return
        ref["quota"] = "unknown"
        self.notice = "正在核对名额是否已归还。请先查询原作业。"
        self._save()
        self.client.return_proof_quota(ref["id"], self.ids[key])
        ref["quota"] = "returned"
        self.notice = "名额和实例槽位已归还。原题仍在验证，不能重复领取。"

    def _reconcile(self):
        if self.phase == "verifying":
            ref = self.record[ROOT]
            job = self.client.get_verification_job(ref["id"])
            require(job.get("node_id") == self.ids[ROOT] and job.get("operation") == "propose_replan"
                    and job.get("node_version") == self.version == ref["version"])
            state = job_state(job)
            if state == "passed":
                result = job["result"]
                require(result.get("target_version") == self.version and result.get("verification_only") is True)
                self.notice = "合并证明已通过预检。请再次提交原方案，等待规划员审批。"
            elif state != "pending":
                self.notice = "未取得有效核验结果，禁止审批。"
                state = "fault"
            ref["job"] = state
            return
        key = "odd" if self.owner else "even"
        ref = self.record[key]
        job_id = ref.get("id")
        if not job_id:
            # Submission lookup has different status vocabulary and omits the
            # node version. Use it only to locate the authoritative job.
            receipt = self.client.lookup_submission(**self._binding(key))
            job_id = receipt.get("job_id")
            if not job_id:
                self.notice = "原提交号暂未查到，保留编号并停止再次提交。"
                return
        self._record_job(key, self.client.get_verification_job(job_id))
