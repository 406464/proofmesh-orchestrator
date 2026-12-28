# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Small, explicit Lean term templates for local graph plans.

The compiler never executes submitted Lean. Matching a template is a plan for
a proof, not a verification result. The actual goal must still be checked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import re


def conjunction(props: Sequence[str]) -> str:
    return " ∧ ".join(f"({p})" for p in props)


def intro(names: Sequence[str]) -> str:
    """A tactic body for the right-associated conjunction, including a unary hub."""
    if len(names) == 1:
        return f"exact {names[0]}"
    parts = [f"And.intro {name} (" for name in names[:-2]]
    return "exact " + "".join(parts) + f"And.intro {names[-2]} {names[-1]}" + ")" * len(parts)


def bindings(ids: Sequence[str], supplied: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Names are local hypotheses or trusted theorem references, never tactic text."""
    if supplied is None:
        return tuple(f"c_{i}" for i in range(len(ids)))
    if set(supplied) != set(ids):
        raise ValueError("root_bindings must match all direct children of the root")
    names = tuple(supplied[node] for node in ids)
    for name in names:
        if (not isinstance(name, str)
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*", name)
                or {"sorry", "sorryAx", "admit", "by", "exact"} & set(name.split("."))):
            raise ValueError("expected a simple Lean declaration name for each root binding")
    if len(set(names)) != len(names):
        raise ValueError("duplicate root binding")
    return names


def project(refs: dict[str, str], parent: str, children: Sequence[str]) -> None:
    """Expose original obligations through the actual parent conjunction tree."""
    tail = refs[parent]
    for child in children[:-1]:
        refs[child] = tail + ".1"
        tail += ".2"
    refs[children[-1]] = tail


def chain_layers(goal: str, props: list[str]) -> list[str]:
    """Recognize only the exact implications emitted by cascade.engine."""
    if len(props) < 2:
        return []
    layers = [props[0]]
    for prop in props[1:]:
        start = f"({layers[-1]}) → ("
        if not prop.startswith(start) or not prop.endswith(")"):
            return []
        current = prop[len(start):-1]
        if not current:
            return []
        layers.append(current)
    return layers if layers[-1] == goal else []


def chain_body(names: Sequence[str], *, has_base: bool) -> str:
    """Compose a block of consecutive implications, then apply the base if present."""
    if len(names) == 1:
        return "exact " + names[0]
    steps = list(names[1:] if has_base else names)
    while len(steps) > 1:
        steps = [
            f"(Function.comp {steps[i + 1]} {steps[i]})" if i + 1 < len(steps) else steps[i]
            for i in range(0, len(steps), 2)
        ]
    return "exact " + steps[0] + (" " + names[0] if has_base else "")


def _simple_atom(prop: str) -> bool:
    # An ungrouped implication, binder, or disjunction may consume the ∧
    # following it. For general Lean expressions require explicit parentheses.
    if not re.fullmatch(r"[\w ().:%*/+=<>≤≥≠^∣-]+", prop):
        return False
    if re.search(r"--|/-|[-=]>|:=|\b(?:if|let|match|fun|forall|exists|by|do)\b", prop):
        return False
    depth = 0
    for char in prop:
        depth += (char == "(") - (char == ")")
        if depth < 0:
            return False
    return depth == 0


def root_body(goal: str, props: list[str], terms: list[str]) -> str:
    """Unknown logical relationships require a human-supplied, checked merge."""
    if goal == "True":
        return "exact True.intro"
    if len(props) == 1 and goal == props[0]:
        return f"exact {terms[0]}"
    if goal == conjunction(props) or (
        all(_simple_atom(p) for p in props) and goal == " ∧ ".join(props)
    ):
        return intro(terms)
    return ""
