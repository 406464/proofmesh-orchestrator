# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import unittest

from proofmesh_orchestrator.cascade import lower_chain_to_parallel_implications
from proofmesh_orchestrator.graph import (
    LogicalDag,
    LogicalNode,
    compile_dag,
)


class GraphCompilerTests(unittest.TestCase):
    def test_high_fanin_and_high_fanout_obey_pm_bounds(self) -> None:
        # 100 prerequisites feeding one subgoal (>32 fan-in AND >8 fan-out)
        leaves = [LogicalNode(f"lem_{i:03d}", f"P_{i}") for i in range(100)]
        mid = LogicalNode("mid_goal", "MidProp", deps=tuple(n.node_id for n in leaves))
        root = LogicalNode("bsd_root", "RootProp", deps=("mid_goal",), is_root=True)
        dag = LogicalDag(module_name="BSD.HighFanin", nodes=tuple(leaves) + (mid, root))

        plan = compile_dag(dag)
        self.assertEqual(plan.logical_edge_count, 101)
        self.assertGreater(plan.synthetic_fanin_nodes, 0)
        self.assertGreater(plan.synthetic_hub_nodes, 0)

        replan_counts = Counter(step.target_logical_id for step in plan.replan_steps)
        # Every target node is replanned at most once (< 5 hard limit in pm-data)
        self.assertTrue(all(c == 1 for c in replan_counts.values()))

        materialized: set[str] = {plan.root_logical_id}
        all_leaves_seen: set[str] = set()
        for step in plan.replan_steps:
            # Parent hub must already exist in PM before being replanned!
            self.assertIn(step.target_logical_id, materialized)
            self.assertTrue(1 <= len(step.children) <= 8)
            for child in step.children:
                self.assertLessEqual(len(child.depends_on), 32)
                self.assertLessEqual(set(child.depends_on), materialized)
                materialized.add(child.logical_id)
                if child.kind == "leaf":
                    all_leaves_seen.add(child.logical_id)

        expected_leaves = {f"lem_{i:03d}" for i in range(100)} | {"mid_goal"}
        self.assertEqual(all_leaves_seen, expected_leaves)

    def test_serial_chain_preserves_order_across_sibling_groups(self) -> None:
        for length, fanout in [(9, 8), (70, 8), (378, 8), (33, 2)]:
            with self.subTest(length=length, fanout=fanout):
                leaves = [
                    LogicalNode(f"step{i}", "True", (f"step{i - 1}",) if i else ())
                    for i in range(length)
                ]
                root = LogicalNode("root", "True", (leaves[-1].node_id,), is_root=True)
                plan = compile_dag(LogicalDag("Tests.Chain", (*leaves, root)), max_fanout=fanout)
                emitted = [
                    child.logical_id
                    for step in plan.replan_steps
                    for child in step.children
                    if child.kind == "leaf"
                ]
                self.assertEqual(emitted, [node.node_id for node in leaves])

    def test_review_sizes_keep_visible_dependencies_and_all_logical_edges(self) -> None:
        for size, expected_steps in [(33, 6), (70, 13), (1024, 153), (15523, 2292)]:
            with self.subTest(size=size):
                leaves = [LogicalNode(f"lemma_{i:04d}", f"1 + {i} = {i} + 1") for i in range(size)]
                root = LogicalNode("root", "True", tuple(n.node_id for n in leaves), True)
                plan = compile_dag(LogicalDag("Lab.Fan", (*leaves, root)))
                self.assertEqual(len(plan.replan_steps), expected_steps)
                self.assertEqual(plan.logical_edges, tuple(("root", n.node_id) for n in leaves))
                self.assertEqual(plan.replan_steps[0].glue_proof, "exact True.intro")
                self.check_order(plan)
        chain = lower_chain_to_parallel_implications(
            module_name="Lab.Chain", chain_layers=[(str(i), f"{i} = {i}") for i in range(379)],
        )
        plan = chain.compiled_plan
        self.assertEqual((chain.parallel_leaf_count, chain.glue_tree_depth), (379, 3))
        self.assertEqual((len(plan.replan_steps), plan.logical_edge_count), (57, 379))
        self.assertFalse(plan.requires_manual_merge)
        self.check_order(plan)

    def check_order(self, plan):
        materialized = {plan.root_logical_id}
        children = {}
        scheduled = [plan.root_logical_id]
        for index, step in enumerate(plan.replan_steps):
            self.assertEqual(scheduled[index], step.target_logical_id)
            self.assertIn(step.target_logical_id, materialized)
            self.assertLessEqual(len(step.children), 8)
            materialized.update(ch.logical_id for ch in step.children)
            for ch in step.children:
                self.assertLessEqual(len(ch.depends_on), 32)
                self.assertTrue(set(ch.depends_on) <= materialized)
                self.assertNotIn(ch.logical_id, children)
                children[ch.logical_id] = ch
                if ch.kind == "domain_hub":
                    scheduled.append(ch.logical_id)
        self.assertEqual(len(plan.replan_steps), len(scheduled))
        self.assertEqual(plan.parent_map.keys(), children.keys())

        def flatten(deps):
            for dep in deps:
                if children[dep].kind == "fanin_agg":
                    yield from flatten(children[dep].depends_on)
                else:
                    yield dep

        self.assertEqual(tuple(flatten(plan.root_dependencies)),
                         tuple(d for owner, d in plan.logical_edges if owner == plan.root_logical_id))

    def test_creation_order_site_ids_and_edge_integrity_are_checked(self):
        nodes = tuple(LogicalNode(f"n{i}", "True") for i in range(4))
        mid = LogicalNode("sub", "True", ("n3", "n1", "n0"))
        root = LogicalNode("r", "True", ("sub", "n2"), True)
        plan = compile_dag(LogicalDag("Lab.Test", (*nodes, mid, root)), max_fanout=2, max_fanin=2)
        plan.validate()
        self.assertEqual(plan.logical_edges, (("sub", "n3"), ("sub", "n1"), ("sub", "n0"),
                                              ("r", "sub"), ("r", "n2")))
        steps = list(plan.replan_steps)
        steps[-1], steps[-2] = steps[-2], steps[-1]
        with self.assertRaisesRegex(ValueError, "dependency not visible"):
            replace(plan, replan_steps=tuple(steps)).validate()
        with self.assertRaisesRegex(ValueError, "target not visible"):
            replace(plan, replan_steps=plan.replan_steps[1:]).validate()
        with self.assertRaisesRegex(ValueError, "logical dependencies"):
            replace(plan, root_dependencies=("sub", "n1")).validate()
        ids = {n: f"site-{i}" for i, n in enumerate([plan.root_logical_id, *plan.parent_map])}
        plan.validate(ids)
        ids["sub"] = ids["n1"]
        with self.assertRaisesRegex(ValueError, "site_ids"):
            plan.validate(ids)
        del ids["sub"]
        with self.assertRaisesRegex(ValueError, "site_ids"):
            plan.validate(ids)

    def test_generated_ids_cannot_shadow_logical_nodes(self):
        for collision in ("__hub_L0_0", "__agg_r_L0_0"):
            leaves = tuple(LogicalNode(n, "P") for n in (collision, "b", "c"))
            root = LogicalNode("r", "True", tuple(n.node_id for n in leaves), True)
            with self.assertRaisesRegex(ValueError, "collides"):
                compile_dag(LogicalDag("Lab.Test", (*leaves, root)), max_fanout=2, max_fanin=2)

    def test_explicit_bindings_and_unknown_root(self):
        graph = _pair()
        names = {"odd": "EdgeLab.odd", "even": "EdgeLab.even"}
        plan = compile_dag(graph, root_bindings=names)
        self.assertFalse(plan.requires_manual_merge)
        self.assertEqual(plan.replan_steps[0].glue_proof, "exact And.intro EdgeLab.even EdgeLab.odd")
        for wrong in ({"even": "H"}, dict(names, even="by trivial"), dict(names, even="EdgeLab.odd")):
            with self.assertRaises(ValueError):
                compile_dag(graph, root_bindings=wrong)
        unknown = compile_dag(_pair("False"))
        self.assertTrue(unknown.to_dict()["requires_manual_merge"])
        self.assertEqual(unknown.replan_steps[0].glue_proof, "")
        nodes = (LogicalNode("x", "P → Q"), LogicalNode("y", "R"),
                 LogicalNode("r", "P → Q ∧ R", ("x", "y"), True))
        self.assertTrue(compile_dag(LogicalDag("Lab.Parens", nodes)).requires_manual_merge)

    def test_rejects_cycles_self_deps_orphans_and_undotted_module(self) -> None:
        with self.assertRaisesRegex(ValueError, "dot"):
            LogicalDag("UndottedModule", (LogicalNode("r", "True", is_root=True),)).validate_and_toposort()

        with self.assertRaisesRegex(ValueError, "self-dependency"):
            LogicalDag(
                "A.B",
                (LogicalNode("r", "True", deps=("r",), is_root=True),),
            ).validate_and_toposort()

        with self.assertRaisesRegex(ValueError, "unreachable"):
            LogicalDag(
                "A.B",
                (
                    LogicalNode("orphan", "True"),
                    LogicalNode("r", "True", is_root=True),
                ),
            ).validate_and_toposort()

        with self.assertRaisesRegex(ValueError, "cycle"):
            LogicalDag(
                "A.B",
                (
                    LogicalNode("a", "A", deps=("b",)),
                    LogicalNode("b", "B", deps=("a",)),
                    LogicalNode("r", "R", deps=("a",), is_root=True),
                ),
            ).validate_and_toposort()


def _proved_graph(plan):
    """Close concrete test leaves, then instantiate every generated obligation."""
    specs = {c.logical_id: c for s in plan.replan_steps for c in s.children}
    names = {}
    lines = ["import Init"]

    def prove(node, prop, deps, binders, body):
        key = f"g{len(names)}"
        params = "".join(f" ({binder} : {specs[d].proposition})" for binder, d in zip(binders, deps))
        if deps:
            args = " ".join(names[d] for d in deps)
            lines.append(f"theorem helper{key}{params} : {prop} := by\n  {body}")
            lines.append(f"theorem {key} : {prop} := helper{key} {args}")
        else:
            lines.append(f"theorem {key} : {prop} := by\n  {body}")
        names[node] = key

    for node, ch in specs.items():
        if ch.kind == "leaf":
            prove(node, ch.proposition, (), (), "intro; rfl" if "→" in ch.proposition else "rfl")
        elif ch.kind == "fanin_agg":
            prove(node, ch.proposition, ch.depends_on,
                  [f"h_{i}" for i in range(len(ch.depends_on))], ch.auto_proof)
    for s in reversed(plan.replan_steps):
        node = s.target_logical_id
        prop = plan.root_proposition if node == plan.root_logical_id else specs[node].proposition
        prove(node, prop, [c.logical_id for c in s.children], s.child_bindings, s.glue_proof)
    lines.append("#print axioms " + names[plan.root_logical_id])
    return "\n".join(lines) + "\n"


def _pair(goal=None):
    even = "(1000 : Nat) % 2 = 0"
    odd = "(1001 : Nat) % 2 = 1"
    return LogicalDag("EdgeLab.Parity", (
        LogicalNode("even", even), LogicalNode("odd", odd),
        LogicalNode("pair", goal or f"{even} ∧ {odd}", ("even", "odd"), True),
    ))


@unittest.skipUnless(os.environ.get("PM_BENCH_LEAN"), "set PM_BENCH_LEAN for compiled proofs")
class RealGlueTests(unittest.TestCase):
    def check_lean(self, source, *, valid=True):
        tool = Path(os.environ["PM_BENCH_LEAN"]).resolve(strict=True)
        env = {"LEAN_SYSROOT": str(tool.parent.parent), "PATH": str(tool.parent)}
        if "SystemRoot" in os.environ:
            env["SystemRoot"] = os.environ["SystemRoot"]
        run = subprocess.run(
            [str(tool), "--stdin", "--json", "-j1", "-DautoImplicit=false", "-DmaxHeartbeats=400000"],
            input=source.encode("utf-8"), capture_output=True, timeout=120, env=env,
        )
        results = [json.loads(line) for line in run.stdout.decode("utf-8", "replace").splitlines()]
        errors = [msg["data"] for msg in results if msg.get("severity") == "error"]
        self.assertEqual(run.returncode, 0 if valid else 1, errors[:1])
        if valid:
            self.assertFalse(errors)
            self.assertTrue(any("does not depend on any axioms" in msg["data"] for msg in results))
        else:
            self.assertTrue(any("mismatch" in error for error in errors), errors[:1])

    def test_both_leaves_correct_but_wrong_root_rejected(self):
        graph = _pair()
        plan = compile_dag(graph, root_bindings={"even": "EdgeLab.even", "odd": "EdgeLab.odd"})
        leaves = "".join(f"theorem EdgeLab.{n.node_id} : {n.proposition} := by decide\n"
                         for n in graph.nodes[:-1])
        prelude = "import Init\n" + leaves + "theorem EdgeLab.pair : "
        merge = " := by\n  " + plan.replan_steps[0].glue_proof + "\n"
        self.check_lean(prelude + plan.root_proposition + merge + "#print axioms EdgeLab.pair\n")
        self.check_lean(prelude + plan.root_proposition.replace("= 1", "= 0") + merge, valid=False)

    def test_reverse_order_conjunction_across_hubs(self):
        leaves = tuple(LogicalNode(f"n{i}", f"{i} = {i}") for i in range(9))
        root = LogicalNode("r", " ∧ ".join(f"({c.proposition})" for c in reversed(leaves)),
                           tuple(c.node_id for c in reversed(leaves)), True)
        plan = compile_dag(LogicalDag("Lab.Multi", (*leaves, root)), max_fanout=4, max_fanin=4)
        self.check_lean(_proved_graph(plan))

    def test_all_chain_leaves_aggregates_hubs_and_root(self):
        plan = lower_chain_to_parallel_implications(
            module_name="Lab.Chain", chain_layers=[(str(i), f"{i} = {i}") for i in range(379)],
        ).compiled_plan
        self.check_lean(_proved_graph(plan))


if __name__ == "__main__":
    unittest.main()
