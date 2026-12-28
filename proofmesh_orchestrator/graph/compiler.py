# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Plan a bounded decomposition tree with explicit proof and dependency checks."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from . import glue

PM_MAX_REPLAN_CHILDREN = 8   # `pm-service/src/planner/mod.rs:703`
PM_MAX_DEPENDS_ON = 32       # `pm-service/src/mcp/child_specs.rs:76`


@dataclass(frozen=True)
class LogicalNode:
    """A mathematical goal in the unconstrained upstream theorem DAG."""

    node_id: str
    proposition: str
    deps: tuple[str, ...] = ()
    is_root: bool = False


@dataclass(frozen=True)
class LogicalDag:
    module_name: str
    nodes: tuple[LogicalNode, ...]
    allowed_imports: tuple[str, ...] = ()

    def validate_and_toposort(self) -> tuple[LogicalNode, list[LogicalNode]]:
        """Validate acyclicity, root uniqueness, no self-edges, and full reachability."""
        if "." not in self.module_name:
            raise ValueError(f"module_name must contain a dot for pm-host, got {self.module_name!r}")
        if not self.nodes:
            raise ValueError("empty DAG")

        by_id: dict[str, LogicalNode] = {}
        roots: list[LogicalNode] = []
        for node in self.nodes:
            if not node.node_id or node.node_id in by_id:
                raise ValueError(f"empty or duplicate node_id: {node.node_id!r}")
            if len(set(node.deps)) != len(node.deps):
                raise ValueError(f"duplicate dependency on {node.node_id}")
            if node.node_id in node.deps:
                raise ValueError(f"self-dependency forbidden on {node.node_id}")
            by_id[node.node_id] = node
            if node.is_root:
                roots.append(node)

        if len(roots) != 1:
            raise ValueError(f"expected exactly 1 root node, found {len(roots)}")
        root = roots[0]

        for node in self.nodes:
            for dep in node.deps:
                if dep not in by_id:
                    raise ValueError(f"node {node.node_id} depends on unknown node {dep}")

        # Reachability from root backwards along `deps`
        reachable: set[str] = {root.node_id}
        stack = [root.node_id]
        while stack:
            cur = stack.pop()
            for dep in by_id[cur].deps:
                if dep not in reachable:
                    reachable.add(dep)
                    stack.append(dep)
        orphans = set(by_id) - reachable
        if orphans:
            raise ValueError(f"unreachable nodes not contributing to root: {sorted(orphans)}")

        # Kahn's topological sort (dependencies strictly before consumers)
        in_degree: dict[str, int] = {nid: len(n.deps) for nid, n in by_id.items()}
        dependents: dict[str, list[str]] = {nid: [] for nid in by_id}
        for node in self.nodes:
            for dep in node.deps:
                dependents[dep].append(node.node_id)

        ready = deque(nid for nid, deg in in_degree.items() if deg == 0)
        topo: list[LogicalNode] = []
        while ready:
            nid = ready.popleft()
            topo.append(by_id[nid])
            for nxt in dependents[nid]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    ready.append(nxt)

        if len(topo) != len(by_id):
            raise ValueError("cycle detected in logical DAG")
        if topo[-1].node_id != root.node_id:
            raise ValueError("root node cannot be a prerequisite of another node")
        return root, topo


@dataclass(frozen=True)
class CompiledChildSpec:
    logical_id: str
    kind: str  # 'domain_hub' | 'fanin_agg' | 'leaf'
    proposition: str
    depends_on: tuple[str, ...]
    auto_proof: str | None = None


@dataclass(frozen=True)
class ReplanStep:
    target_logical_id: str
    children: tuple[CompiledChildSpec, ...]
    glue_proof: str
    child_bindings: tuple[str, ...] = ()


@dataclass(frozen=True)
class CompiledPlan:
    module_name: str
    root_logical_id: str
    root_proposition: str
    allowed_imports: tuple[str, ...]
    max_fanout: int
    max_fanin: int
    replan_steps: tuple[ReplanStep, ...]
    logical_edge_count: int
    synthetic_fanin_nodes: int
    synthetic_hub_nodes: int
    parent_map: dict[str, str] = field(default_factory=dict)
    # (consumer, prerequisite), in input order, before folding.
    logical_edges: tuple[tuple[str, str], ...] = ()
    root_dependencies: tuple[str, ...] = ()
    requires_manual_merge: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def validate(self, site_ids: Mapping[str, str] | None = None) -> None:
        """Check creation order and recover the original ordered prerequisites.

        site_ids, when supplied, is a complete one-to-one mapping including the
        root. This is a local structural check, not authorization to publish.
        """
        if not (2 <= self.max_fanout <= PM_MAX_REPLAN_CHILDREN
                and 2 <= self.max_fanin <= PM_MAX_DEPENDS_ON):
            raise ValueError("invalid plan bounds")
        root = self.root_logical_id
        available = {root}
        pending = {root} if self.replan_steps else set()
        specs: dict[str, CompiledChildSpec] = {}
        for step in self.replan_steps:
            target = step.target_logical_id
            if target not in pending:
                raise ValueError(f"replan target not visible or already used: {target}")
            pending.remove(target)
            batch = {child.logical_id for child in step.children}
            if not 1 <= len(step.children) <= self.max_fanout:
                raise ValueError("invalid replan batch size")
            if len(batch) != len(step.children) or batch & available:
                raise ValueError("duplicate materialized node")
            if len(step.child_bindings) != len(batch) or len(set(step.child_bindings)) != len(batch):
                raise ValueError("missing or duplicate glue binding")
            if self.requires_manual_merge and target == root:
                if step.glue_proof:
                    raise ValueError("manual root must have no generated proof")
            elif not step.glue_proof.startswith("exact "):
                raise ValueError("missing generated proof body")
            # Sibling IDs become visible in one Host operation.
            available.update(batch)
            for child in step.children:
                cid, deps = child.logical_id, child.depends_on
                if self.parent_map.get(cid) != target:
                    raise ValueError(f"inconsistent parent for {cid}")
                if len(deps) > self.max_fanin or cid in deps or len(set(deps)) != len(deps):
                    raise ValueError(f"invalid dependencies on {cid}")
                for dep in deps:
                    if dep not in available:
                        raise ValueError(f"dependency not visible when creating {cid}: {dep}")
                if child.kind == "domain_hub":
                    if deps:
                        raise ValueError("a grouping hub cannot have scheduler dependencies")
                    pending.add(cid)
                elif child.kind == "fanin_agg":
                    if len(deps) < 2 or not child.auto_proof:
                        raise ValueError("incomplete fan-in aggregate")
                elif child.kind != "leaf":
                    raise ValueError("unknown child kind")
                specs[cid] = child

        if pending or set(specs) != self.parent_map.keys():
            raise ValueError("incomplete decomposition tree")
        if site_ids is not None:
            if (site_ids.keys() != available
                    or any(not isinstance(v, str) or not v.strip() for v in site_ids.values())
                    or len(set(site_ids.values())) != len(available)):
                raise ValueError("site_ids must map every logical ID to a distinct site ID")

        if len(self.root_dependencies) > self.max_fanin:
            raise ValueError("root fan-in above limit")
        # Expanding aggregates only (never a logical node's own dependencies)
        # must reproduce each owner's input tuple, not just the total edge count.
        originals = {nid: [] for nid, ch in specs.items() if ch.kind == "leaf"}
        originals[root] = []
        for owner, dep in self.logical_edges:
            if owner not in originals or dep not in originals or dep in (root, owner):
                raise ValueError("unknown or self-referencing logical edge")
            originals[owner].append(dep)
        if len(self.logical_edges) != self.logical_edge_count:
            raise ValueError("inconsistent logical edge count")
        used: set[str] = set()

        def expand(ids: tuple[str, ...]) -> Iterator[str]:
            for nid in ids:
                if nid not in specs or specs[nid].kind == "domain_hub":
                    raise ValueError("invalid folded dependency")
                if specs[nid].kind == "leaf":
                    yield nid
                else:
                    if nid in used:
                        raise ValueError("reused or cyclic fan-in aggregate")
                    used.add(nid)
                    yield from expand(specs[nid].depends_on)

        for owner, expected in originals.items():
            folded = self.root_dependencies if owner == root else specs[owner].depends_on
            if list(expand(folded)) != expected:
                raise ValueError(f"lost or reordered logical dependencies on {owner}")
        if (len(used) != self.synthetic_fanin_nodes
                or sum(s.kind == "fanin_agg" for s in specs.values()) != len(used)
                or sum(s.kind == "domain_hub" for s in specs.values()) != self.synthetic_hub_nodes):
            raise ValueError("inconsistent synthetic node counts")


def compile_dag(
    dag: LogicalDag,
    *,
    max_fanout: int = PM_MAX_REPLAN_CHILDREN,
    max_fanin: int = PM_MAX_DEPENDS_ON,
    root_bindings: Mapping[str, str] | None = None,
) -> CompiledPlan:
    """Plan one root locally. Explicit root bindings refer to its immediate children.

    Glue uses positional c_i child hypotheses by default and h_i for fan-in
    prerequisites. A site adapter must bind these to the actual Host IDs.
    An empty root body with requires_manual_merge=True blocks automatic merging.

    Guarantees:
    1. Root task starts as a single root node (`manage_task(action='create')`).
    2. Every `ReplanStep` has `1 <= len(children) <= max_fanout` (default 8) and targets
       each internal node at most once (`replan_count == 1 < 5`).
    3. Every `CompiledChildSpec` has `len(depends_on) <= max_fanin` (default 32); high fan-in
       nodes receive deterministic, lossless groups of prerequisites.
    """
    if not (2 <= max_fanout <= PM_MAX_REPLAN_CHILDREN):
        raise ValueError(f"max_fanout must be in 2..={PM_MAX_REPLAN_CHILDREN}")
    if not (2 <= max_fanin <= PM_MAX_DEPENDS_ON):
        raise ValueError(f"max_fanin must be in 2..={PM_MAX_DEPENDS_ON}")

    root, topo = dag.validate_and_toposort()
    prop_by_id: dict[str, str] = {n.node_id: n.proposition for n in topo}
    edges = tuple((n.node_id, d) for n in dag.nodes for d in n.deps)

    inputs = [prop_by_id[n] for n in root.deps]
    chain = glue.chain_layers(root.proposition, inputs)
    # A chain can summarize a contiguous block i..j by P_j (if it starts
    # at the base) or P_(i-1) → P_j. Every prerequisite still has its edge.
    spans = {name: (i, i) for i, name in enumerate(root.deps)} if chain else {}

    def compose(ids: Sequence[str], names: Sequence[str], target: str) -> tuple[str, str]:
        first, last = spans[ids[0]][0], spans[ids[-1]][1]
        spans[target] = first, last
        prop = chain[last] if first == 0 else f"({chain[first - 1]}) → ({chain[last]})"
        return prop, glue.chain_body(names, has_base=first == 0)

    # Fold large dependency lists into bounded groups before building the tree.
    ordered_children: list[CompiledChildSpec] = []
    synthetic_fanin = 0

    def fold_deps(owner_id: str, raw_deps: tuple[str, ...]) -> tuple[str, ...]:
        nonlocal synthetic_fanin
        current = list(raw_deps)
        level = 0
        while len(current) > max_fanin:
            next_level: list[str] = []
            for chunk_idx in range(0, len(current), max_fanin):
                chunk = current[chunk_idx : chunk_idx + max_fanin]
                if len(chunk) == 1:
                    next_level.append(chunk[0])
                    continue
                synthetic_fanin += 1
                agg_id = f"__agg_{owner_id}_L{level}_{chunk_idx // max_fanin}"
                if agg_id in prop_by_id:
                    raise ValueError(f"synthetic ID collides with logical node: {agg_id}")
                binders = [f"h_{i}" for i in range(len(chunk))]
                if chain and owner_id == root.node_id:
                    agg_prop, auto = compose(chunk, binders, agg_id)
                else:
                    agg_prop = glue.conjunction([prop_by_id[d] for d in chunk])
                    auto = glue.intro(binders)
                prop_by_id[agg_id] = agg_prop
                ordered_children.append(
                    CompiledChildSpec(
                        logical_id=agg_id,
                        kind="fanin_agg",
                        proposition=agg_prop,
                        depends_on=tuple(chunk),
                        auto_proof=auto,
                    )
                )
                next_level.append(agg_id)
            current = next_level
            level += 1
        return tuple(current)

    for node in topo:
        if node.node_id == root.node_id:
            continue
        folded = fold_deps(node.node_id, node.deps)
        ordered_children.append(
            CompiledChildSpec(
                logical_id=node.node_id,
                kind="leaf",
                proposition=node.proposition,
                depends_on=folded,
                auto_proof=None,
            )
        )

    root_folded_deps = fold_deps(root.node_id, root.deps)

    # Build from leaves up but publish from the root down. Reverse the layers
    # only. Reversing batches within a layer would invert topological order.
    # A chain has a base and ordered, independent implication leaves. Merge
    # complete contiguous blocks locally rather than asking Lean to normalize
    # hundreds of projections at the root. Auxiliary aggregates stay separate.
    frontier = set(root_folded_deps) if chain else set()

    def composable(ids: Sequence[str]) -> bool:
        # Do not combine repeated stages (a group and its premises), or
        # mix a required root input with the auxiliaries used to derive it.
        if not all(n in spans for n in ids):
            return False
        if len(frontier.intersection(ids)) not in (0, len(ids)):
            return False
        return all(spans[a][1] + 1 == spans[b][0] for a, b in zip(ids, ids[1:]))

    layers: list[list[ReplanStep]] = []
    current = ordered_children
    while len(current) > max_fanout:
        layer: list[ReplanStep] = []
        next_layer: list[CompiledChildSpec] = []
        for offset in range(0, len(current), max_fanout):
            group = tuple(current[offset:offset + max_fanout])
            hub_id = f"__hub_L{len(layers)}_{len(layer)}"
            if hub_id in prop_by_id:
                raise ValueError(f"synthetic ID collides with logical node: {hub_id}")
            ids = [c.logical_id for c in group]
            names = glue.bindings(ids)
            if composable(ids):
                hub_prop, body = compose(ids, names, hub_id)
                if ids[0] in frontier:
                    frontier.difference_update(ids)
                    frontier.add(hub_id)
            else:
                hub_prop = glue.conjunction([c.proposition for c in group])
                body = glue.intro(names)
            prop_by_id[hub_id] = hub_prop
            layer.append(ReplanStep(hub_id, group, body, names))
            next_layer.append(CompiledChildSpec(hub_id, "domain_hub", hub_prop, ()))
        layers.append(layer)
        current = next_layer

    top_ids = [child.logical_id for child in current]
    names = glue.bindings(top_ids, root_bindings)
    steps = [step for layer in reversed(layers) for step in layer]
    if current:
        refs = dict(zip(top_ids, names))
        for step in steps:
            target = step.target_logical_id
            if target in refs and target not in spans:
                glue.project(refs, target, [c.logical_id for c in step.children])
        if frontier:
            order = sorted(frontier, key=spans.__getitem__)
            proof = glue.chain_body([refs[n] for n in order], has_base=True)
        else:
            proof = glue.root_body(root.proposition, inputs, [refs[n] for n in root.deps])
        steps.insert(0, ReplanStep(root.node_id, tuple(current), proof, names))

    plan = CompiledPlan(
        module_name=dag.module_name,
        root_logical_id=root.node_id,
        root_proposition=root.proposition,
        allowed_imports=dag.allowed_imports,
        max_fanout=max_fanout,
        max_fanin=max_fanin,
        replan_steps=tuple(steps),
        logical_edge_count=len(edges),
        logical_edges=edges,
        root_dependencies=root_folded_deps,
        requires_manual_merge=bool(steps and not steps[0].glue_proof),
        synthetic_fanin_nodes=synthetic_fanin,
        synthetic_hub_nodes=sum(len(layer) for layer in layers),
        parent_map={c.logical_id: s.target_logical_id for s in steps for c in s.children},
    )
    plan.validate()
    return plan
