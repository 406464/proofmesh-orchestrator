"""Parallel implication-step lowering and LCA reverse-dependency cascade invalidation."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from typing import Any, Literal

from ..graph.compiler import (
    PM_MAX_REPLAN_CHILDREN,
    CompiledPlan,
    LogicalDag,
    LogicalNode,
    compile_dag,
)
from ..transport.pm_client import DISPATCH_BATCH_LIMIT

ChangeKind = Literal["proof_only", "statement_changed"]


@dataclass(frozen=True)
class ImplicationChainPlan:
    """Result of lowering an N-layer serial chain into N+1 `depends_on=[]` parallel leaves."""

    original_depth: int
    parallel_leaf_count: int
    glue_tree_depth: int
    compiled_plan: CompiledPlan

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_depth": self.original_depth,
            "parallel_leaf_count": self.parallel_leaf_count,
            "glue_tree_depth": self.glue_tree_depth,
            "compiled_plan": self.compiled_plan.to_dict(),
        }


def lower_chain_to_parallel_implications(
    *,
    module_name: str,
    chain_layers: list[tuple[str, str]],
    max_fanout: int = PM_MAX_REPLAN_CHILDREN,
) -> ImplicationChainPlan:
    """Decouple a deep serial chain `H_0 -> H_1 -> ... -> H_k` into 100% parallel OPEN leaves.

    In `pm-host`, `claim/sql.rs` blocks claiming any node whose `depends_on` is not yet
    `VERIFIED`. By lowering layer `i` into an implication obligation `S_i : (P_{i-1}) -> (P_i)`
    with `depends_on = ()`, all `k + 1` leaves become claimable and formally verifiable via
    `lean4:l1` in parallel at t=0, combined by a `ceil(log_8(k + 1))`-deep mechanical glue tree.
    """
    if len(chain_layers) < 2:
        raise ValueError("chain_layers requires at least 2 layers (base + target)")

    leaves: list[LogicalNode] = []
    base_id, base_prop = chain_layers[0]
    leaves.append(LogicalNode(node_id=f"step_0_{base_id}", proposition=base_prop, deps=()))

    for idx in range(1, len(chain_layers)):
        prev_id, prev_prop = chain_layers[idx - 1]
        cur_id, cur_prop = chain_layers[idx]
        imp_prop = f"({prev_prop}) → ({cur_prop})"
        leaves.append(
            LogicalNode(
                node_id=f"step_{idx}_{prev_id}_to_{cur_id}",
                proposition=imp_prop,
                deps=(),
            )
        )

    final_id, final_prop = chain_layers[-1]
    root_node = LogicalNode(
        node_id=f"root_{final_id}",
        proposition=final_prop,
        deps=(),  # Combined via decomposition tree children, leaving leaves with zero inter-leaf deps
        is_root=True,
    )

    dag_for_tree = LogicalDag(
        module_name=module_name,
        nodes=tuple(leaves) + (
            LogicalNode(
                node_id=root_node.node_id,
                proposition=root_node.proposition,
                deps=tuple(n.node_id for n in leaves),
                is_root=True,
            ),
        ),
    )
    # Compile the balanced fan-out hub tree while keeping every leaf's `depends_on == ()`!
    raw_plan = compile_dag(dag_for_tree, max_fanout=max_fanout)

    # Calculate hub tree depth from parent_map
    max_depth = 0
    for leaf in leaves:
        d = 0
        cur: str | None = leaf.node_id
        while cur and cur in raw_plan.parent_map:
            d += 1
            cur = raw_plan.parent_map.get(cur)
        max_depth = max(max_depth, d)

    return ImplicationChainPlan(
        original_depth=len(chain_layers) - 1,
        parallel_leaf_count=len(leaves),
        glue_tree_depth=max_depth,
        compiled_plan=raw_plan,
    )


@dataclass(frozen=True)
class CascadeImpact:
    changed_node_id: str
    change_kind: ChangeKind
    invalidated_closure_nodes: tuple[str, ...]
    reusable_unchanged_nodes: tuple[str, ...]
    pm_leaf_reverify_nodes: tuple[str, ...]
    dispatch_freeze_batches: tuple[tuple[str, ...], ...]
    lca_replan_target: str | None
    lca_keep_children: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_cascade_impact(
    dag: LogicalDag,
    *,
    changed_node_id: str,
    change_kind: ChangeKind,
    parent_map: dict[str, str] | None = None,
    direct_children_map: dict[str, tuple[str, ...]] | None = None,
) -> CascadeImpact:
    """Compute exact invalidation scope, reusable branches, freeze batches, and LCA replan target.

    Covers both accounting models:
    - `invalidated_closure_nodes`: PMEV source-closure bundling model (e.g. `consecutive/run.py`),
      where changing `pairStep` invalidates `{pairStep, pairEven, sixDividesThreeConsecutive}`
      while preserving independent `tripleStep`.
    - `pm_leaf_reverify_nodes`: PM Host typed-hypothesis leaf model (`verifier/assembly.rs`),
      where `proof_only` only needs to re-verify `changed_node_id` (+ whole-task merge), whereas
      `statement_changed` must freeze & rebase all reverse-`depends_on` descendants via their LCA.
    """
    if change_kind not in ("proof_only", "statement_changed"):
        raise ValueError(f"invalid change_kind: {change_kind}")

    root, topo = dag.validate_and_toposort()
    all_ids = [n.node_id for n in topo]
    if changed_node_id not in all_ids:
        raise ValueError(f"unknown changed_node_id: {changed_node_id}")

    reverse_adj: dict[str, list[str]] = {nid: [] for nid in all_ids}
    for node in topo:
        for dep in node.deps:
            reverse_adj[dep].append(node.node_id)

    # BFS along reverse dependency edges to find all transitive downstream consumers
    visited: set[str] = {changed_node_id}
    queue = deque([changed_node_id])
    while queue:
        cur = queue.popleft()
        for consumer in reverse_adj[cur]:
            if consumer not in visited:
                visited.add(consumer)
                queue.append(consumer)

    topo_order_index = {nid: idx for idx, nid in enumerate(all_ids)}
    invalidated_closure = tuple(sorted(visited, key=lambda x: topo_order_index[x]))
    reusable = tuple(nid for nid in all_ids if nid not in visited)

    if change_kind == "proof_only":
        return CascadeImpact(
            changed_node_id=changed_node_id,
            change_kind=change_kind,
            invalidated_closure_nodes=invalidated_closure,
            reusable_unchanged_nodes=reusable,
            pm_leaf_reverify_nodes=(changed_node_id,),
            dispatch_freeze_batches=(),
            lca_replan_target=None,
            lca_keep_children=reusable,
        )

    # `statement_changed`: freeze all affected nodes in batches of <= 50 (`planner/mod.rs:405`)
    batches = tuple(
        invalidated_closure[i : i + DISPATCH_BATCH_LIMIT]
        for i in range(0, len(invalidated_closure), DISPATCH_BATCH_LIMIT)
    )

    if not parent_map:
        compiled = compile_dag(dag)
        parent_map = compiled.parent_map
        direct_children_map = {
            step.target_logical_id: tuple(c.logical_id for c in step.children)
            for step in compiled.replan_steps
        }

    # Find Lowest Common Ancestor (LCA) in the PM decomposition tree containing all non-root affected nodes
    non_root_affected = [nid for nid in invalidated_closure if nid != root.node_id]
    if not non_root_affected:
        lca = root.node_id
    else:
        def ancestor_chain(nid: str) -> list[str]:
            chain: list[str] = []
            cur = parent_map.get(nid, root.node_id)
            while True:
                chain.append(cur)
                if cur == root.node_id or cur not in parent_map:
                    break
                cur = parent_map[cur]
            return list(reversed(chain))  # [root, ..., immediate_parent]

        chains = [ancestor_chain(nid) for nid in non_root_affected]
        lca = root.node_id
        for candidate_tuple in zip(*chains):
            if len(set(candidate_tuple)) == 1:
                lca = candidate_tuple[0]
            else:
                break

    # Direct children of `lca` whose entire subtree has zero intersection with `visited` can be passed in `keep_children`
    subtree_dirty: set[str] = set()
    for nid in non_root_affected:
        cur: str | None = nid
        while cur and cur != lca:
            subtree_dirty.add(cur)
            cur = parent_map.get(cur)

    lca_children = (direct_children_map or {}).get(lca, ())
    keep_children = tuple(cid for cid in lca_children if cid not in subtree_dirty)

    return CascadeImpact(
        changed_node_id=changed_node_id,
        change_kind=change_kind,
        invalidated_closure_nodes=invalidated_closure,
        reusable_unchanged_nodes=reusable,
        pm_leaf_reverify_nodes=invalidated_closure,
        dispatch_freeze_batches=batches,
        lca_replan_target=lca,
        lca_keep_children=keep_children,
    )
