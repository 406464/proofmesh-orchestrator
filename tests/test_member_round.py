# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Regression cases for the isolated Host pilot. No real member or remote endpoint."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from proofmesh_orchestrator.member import MemberRound, serve_member
from proofmesh_orchestrator.member_round import job_state
from proofmesh_orchestrator.bench_board import NODES, Problem
from proofmesh_orchestrator.transport.http_pool import HttpEndpointClient, UncertainWriteError
from proofmesh_orchestrator.transport.pm_client import ProposalReviewPending, ProposalVerificationPending


class HostPilotTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.client = c = Mock()
        self.task = "lab_0123456789ab"
        self.identity = {"ok": True, "roles": ["prover"], "member_id": "Alice"}
        c.whoami.return_value = self.identity
        self.round = self.connect()
        self.root = self.node("pair")
        self.raw = dict(task_id=self.task, module_name="EdgeLab.Parity", backend="lean",
                        imports=["Init"], frozen_statement=NODES["pair"].proposition,
                        owner_planner="Bob", nodes=[self.root], status="ACTIVE",
                        server_time=1000, dispatch_enabled=True)
        c.get_task_etag_cached.return_value = self.raw
        self.proposal = dict(task_id=self.task, status="PENDING", proposal_id="p1",
                             target_node_id=self.root["node_id"], proposer_member="Alice",
                             target_version=1, child_specs=[dict(c) for c in self.round.children],
                             glue_proof=self.round.glue)
        c.list_proposals.return_value = dict(task_id=self.task, proposals=[self.proposal])

    def connect(self):
        return MemberRound(self.client, self.directory, port=19090, task_id=self.task)

    def node(self, key):
        return dict(node_id=self.round.ids[key], status="OPEN", version=1,
                    statement=NODES[key].proposition, imports=["Init"], depends_on=[],
                    parent_node_id=None if key == "pair" else self.round.ids["pair"])

    def act(self, name, **extras):
        return self.round.act(dict(action=name, revision=self.round.snapshot()["revision"], **extras))

    def planner(self):
        self.identity.update(member_id="Bob", roles=["planner"], planner_can_approve_replan=True)
        self.round = self.connect()

    def approve(self):
        self.proposal.update(status="APPROVED", reviewed_by="Bob")
        self.root.update(status="DECOMPOSED", version=2)
        self.even, self.odd = self.node("even"), self.node("odd")
        self.raw["nodes"].extend((self.even, self.odd))

    def claim(self):
        self.approve()
        def claim_node(node, **opts):
            self.even.update(status="LEASED", lease_epoch=1, draft_lease_matches=True, lease_expires_at=1100)
            return dict(self.even, task_id=self.task)
        self.client.claim_node.side_effect = claim_node
        self.act("claim_even")

    def test_session_authentication_and_read_only_refresh(self):
        with serve_member(self.round) as url:
            base, nonce = url.split("#")
            http = HttpEndpointClient(base)
            self.addCleanup(http.close)
            path = "/member/state"
            self.assertEqual(http.request("GET", path).status, 403)
            headers = {"X-Lab-Session": nonce}
            reply = http.request("GET", path, headers=headers)
            self.assertEqual(reply.status, 200)
            for secret in (nonce, "Alice", "Bob"):
                self.assertNotIn(secret, reply.body.decode())
            self.assertEqual(http.request("POST", "/member/action", headers=headers,
                json_body=dict(revision=reply.json()["revision"], action="approve", confirm=True)).status, 403)
            self.assertEqual(http.request("GET", path, headers={**headers, "Host": "outside.invalid"}).status, 403)
        self.client.review_replan_proposal_rest.assert_not_called()

    def test_must_use_two_identities_even_if_both_have_permission(self):
        self.planner()
        self.proposal["proposer_member"] = "boB"
        with self.assertRaises(Problem):
            self.round.snapshot()

    def test_review_requires_explicit_confirmation_and_fresh_proposal(self):
        self.planner()
        with self.assertRaises(Problem):
            self.act("approve")
        rev = self.round.snapshot()["revision"]
        self.proposal["proposal_id"] = "p2"
        with self.assertRaises(Problem):
            self.round.act(dict(revision=rev, action="approve", confirm=True))
        self.client.review_replan_proposal_rest.assert_not_called()
        self.client.review_replan_proposal_rest.side_effect = ProposalReviewPending(3)
        result = self.act("approve", confirm=True)
        self.assertEqual(result["phase"], "pending")
        self.client.review_replan_proposal_rest.assert_called_once()

    def test_refuses_changed_glue_version_and_imports(self):
        self.planner()
        for key, value in [("glue_proof", "by sorry"), ("target_version", 2), ("keep_children", ["x"])]:
            old = self.proposal.get(key)
            self.proposal[key] = value
            with self.assertRaises(Problem):
                self.act("approve", confirm=True)
            self.proposal[key] = old
        self.proposal["child_specs"][0]["imports"] = ["Lean"]
        with self.assertRaises(Problem):
            self.act("approve", confirm=True)
        self.client.review_replan_proposal_rest.assert_not_called()

    def test_no_plan_commit_during_pending_glue(self):
        self.client.list_proposals.return_value["proposals"] = []
        self.client.propose_split.side_effect = ProposalVerificationPending("j1", 1, 2)
        self.assertEqual(self.act("propose")["actions"], ["reconcile"])
        self.client.get_verification_job.return_value = dict(node_id=self.root["node_id"],
            operation="propose_replan", node_version=1, pending=False, status="DONE",
            result=dict(ok=True, verified=True, trusted=True, verification_only=True,
                        outcome="passed", target_version=1))
        self.assertEqual(self.act("reconcile")["actions"], ["propose"])
        self.client.propose_split.assert_called_once()

    def test_wrong_leaf_wrong_holder_expired_and_stale_epoch(self):
        self.claim()
        with self.assertRaises(Problem):
            self.act("claim_odd")
        for key, val in [("lease_epoch", 2), ("draft_lease_matches", False), ("lease_expires_at", 999)]:
            old = self.even[key]
            self.even[key] = val
            with self.assertRaises(Problem):
                self.act("submit_even")
            self.even[key] = old
        self.client.submit_final.assert_not_called()

    def test_reconcile_ambiguous_post_across_restart(self):
        self.claim()
        self.client.submit_final.side_effect = UncertainWriteError("timeout")
        with self.assertRaises(UncertainWriteError):
            self.act("submit_even")
        binding = self.round._binding("even")
        self.round = self.connect()
        self.assertEqual(self.round.snapshot()["actions"], ["reconcile"])
        self.client.lookup_submission.return_value = dict(**binding, status="succeeded", job_id="j")
        self.client.get_verification_job.return_value = dict(**binding, status="DONE",
            node_version=1, operation="submit_proof", job_id="j", pending=False,
            result=dict(status="VERIFIED", verified=True, trusted=True, ok=True,
                        version=1, lease_epoch=1, node_id=self.even["node_id"], task_id=self.task))
        self.assertEqual(self.act("reconcile")["items"][1]["job"], "passed")
        self.client.submit_final.assert_called_once()
        self.client.lookup_submission.assert_called_once_with(**binding)
        self.client.get_verification_job.assert_called_once_with("j")

    def test_no_release_on_timeout(self):
        self.claim()
        def timeout(**kwargs):
            kwargs.pop("proof_body")
            return dict(kwargs, job_id="j", node_version=1, operation="submit_proof",
                        status="DONE", pending=False, result=dict(ok=False, retryable=True))
        self.client.submit_final.side_effect = timeout
        self.assertEqual(self.act("fail_even")["actions"], ["reconcile"])
        with self.assertRaises(Problem):
            self.act("release_even")
        self.assertEqual(job_state(dict(status="DONE", pending=False, result={"ok": True})), "fault")

    def offer(self, **extra):
        self.claim()
        def submit(**kwargs):
            kwargs.pop("proof_body")
            self.even.update(status="VERIFYING", lease_epoch=None, draft_lease_matches=False)
            job = dict(kwargs, job_id="j", node_version=1, operation="submit_proof",
                       status="QUEUED", pending=True, verifier_accepted=True, verification_locked=True,
                       quota_occupied=True, quota_released_early=False, can_release_after_submit=True,
                       release_action={"tool": "manage_lease", "arguments": {
                           "action": "release_after_submit", "job_id": "j"}})
            job.update(extra)
            self.client.get_verification_job.return_value = job
            return job
        self.client.submit_final.side_effect = submit
        return self.act("submit_even")

    def test_return_requires_confirmation_then_read_then_one_write(self):
        state = self.offer()
        self.assertEqual(state["actions"], ["reconcile", "return_quota"])
        self.assertEqual(state["items"][1]["quota"], "available")
        with self.assertRaises(Problem):
            self.act("return_quota")
        self.client.return_proof_quota.assert_not_called()
        result = self.act("return_quota", confirm=True)
        self.client.get_verification_job.assert_called_once_with("j")
        self.client.return_proof_quota.assert_called_once_with("j", self.even["node_id"])
        self.client.call_mcp_tool.assert_not_called()
        self.assertEqual(result["actions"], ["reconcile"])
        self.assertEqual(result["items"][1]["quota"], "returned")
        with self.assertRaises(Problem):
            self.round.act(dict(action="return_quota", confirm=True, revision=state["revision"]))

    def test_unconfirmed_and_disabled_are_read_only(self):
        for extra in [dict(verifier_accepted=False), dict(verification_locked=False),
                      dict(can_release_after_submit=False), dict(quota_occupied=1),
                      dict(release_action={"tool":"save_checkpoint"}),
                      dict(release_action={"tool":"manage_lease","arguments":{
                          "action":"release_after_submit","job_id":"another"}})]:
            with self.subTest(extra=extra):
                with TemporaryDirectory() as directory:
                    self.directory = Path(directory)
                    self.round = self.connect()
                    self.raw["nodes"] = [self.root]
                    self.proposal["status"] = "PENDING"
                    self.assertEqual(self.offer(**extra)["actions"], ["reconcile"])
                    self.client.return_proof_quota.assert_not_called()

    def test_new_epoch_or_changed_job_never_releases(self):
        self.offer()
        self.even["lease_epoch"] = 2
        self.assertEqual(self.round.snapshot()["actions"], ["reconcile"])
        self.even["lease_epoch"] = None
        self.client.get_verification_job.return_value["node_version"] = 2
        with self.assertRaises(Problem):
            self.act("return_quota", confirm=True)
        self.client.return_proof_quota.assert_not_called()

    def test_lost_quota_reply_recovers_without_replay(self):
        self.offer()
        self.client.return_proof_quota.side_effect = UncertainWriteError("timeout")
        with self.assertRaises(UncertainWriteError):
            self.act("return_quota", confirm=True)
        self.round = self.connect()
        self.assertEqual(self.round.snapshot()["actions"], ["reconcile"])
        self.client.get_verification_job.return_value.update(
            quota_occupied=False, quota_released_early=True, can_release_after_submit=False)
        state = self.act("reconcile")
        self.assertEqual(state["actions"], ["reconcile"])
        self.assertEqual(state["items"][1]["quota"], "returned")
        self.client.return_proof_quota.assert_called_once()

    def test_terminal_before_confirmation_needs_no_write(self):
        self.offer()
        job = self.client.get_verification_job.return_value
        job.update(pending=False, status="DONE", result={"trusted":True, "ok":False,
                                                        "execution_class":"PROOF_REJECTED"})
        self.act("return_quota", confirm=True)
        self.client.return_proof_quota.assert_not_called()
        self.even.update(status="OPEN")
        self.assertEqual(self.round.snapshot()["actions"],["claim_even"])

    def test_preflight_is_not_merge(self):
        self.approve()
        self.raw["status"] = "PREFLIGHT_PASSED"
        with self.assertRaises(Problem):
            self.round.snapshot()
        self.even["status"] = self.odd["status"] = "VERIFIED"
        self.assertEqual(self.round.snapshot()["phase"], "preflight")
        self.raw["status"] = "MERGED"
        self.assertEqual(self.round.snapshot()["phase"], "merged")
