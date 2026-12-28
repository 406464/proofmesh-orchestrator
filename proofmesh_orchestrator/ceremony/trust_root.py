"""Offline multi-party TrustRoot signing ceremony generator for `xtask release` & `pmev-pack`."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Any

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _validate_pubkeys(label: str, keys: tuple[str, ...], threshold: int) -> None:
    if len(keys) < 2:
        raise ValueError(f"{label} requires at least 2 multi-party public keys, got {len(keys)}")
    if len(set(keys)) != len(keys):
        raise ValueError(f"{label} contains duplicate public keys")
    for k in keys:
        if not _HEX64_RE.fullmatch(k):
            raise ValueError(f"{label} key must be 64 lowercase hex chars: {k!r}")
    if not (2 <= threshold <= len(keys)):
        raise ValueError(f"{label} production threshold must be in 2..={len(keys)}, got {threshold}")


@dataclass(frozen=True)
class CeremonySpec:
    update_root_pubkeys: tuple[str, ...]
    update_root_threshold: int
    update_release_pubkeys: tuple[str, ...]
    update_release_threshold: int
    pack_base_pubkeys: tuple[str, ...]
    pack_base_threshold: int
    pack_extension_pubkeys: tuple[str, ...] = ()
    pack_extension_threshold: int | None = None
    root_valid_days: int = 730
    pack_root_version: int = 1

    def validate(self) -> None:
        _validate_pubkeys("update_root", self.update_root_pubkeys, self.update_root_threshold)
        _validate_pubkeys("update_release", self.update_release_pubkeys, self.update_release_threshold)
        _validate_pubkeys("pack_base", self.pack_base_pubkeys, self.pack_base_threshold)

        ext_thresh = self.pack_extension_threshold or self.pack_base_threshold
        if self.pack_extension_pubkeys:
            _validate_pubkeys("pack_extension", self.pack_extension_pubkeys, ext_thresh)
        elif ext_thresh != self.pack_base_threshold:
            raise ValueError("without pack_extension_pubkeys, extension threshold must equal pack_base_threshold")

        u_root = set(self.update_root_pubkeys)
        u_rel = set(self.update_release_pubkeys)
        p_base = set(self.pack_base_pubkeys)
        p_ext = set(self.pack_extension_pubkeys)

        if u_root & u_rel:
            raise ValueError("update_root_pubkeys and update_release_pubkeys must be strictly disjoint")
        if p_base & p_ext:
            raise ValueError("pack_base_pubkeys and pack_extension_pubkeys must be strictly disjoint")
        if (u_root | u_rel) & (p_base | p_ext):
            raise ValueError(
                "worker self-update keys and CAS pack signing keys must be strictly disjoint (BASE_PACKS.md)"
            )


@dataclass(frozen=True)
class CeremonyPlan:
    update_root_draft_cmd: tuple[str, ...]
    update_root_merge_cmd: tuple[str, ...]
    pack_root_draft_cmd: tuple[str, ...]
    pack_root_merge_cmd: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_ceremony_plan(spec: CeremonySpec) -> CeremonyPlan:
    """Validate disjoint multi-party key thresholds and emit exact offline signing commands."""
    spec.validate()

    u_draft = ["cargo", "run", "-q", "-p", "xtask", "--", "release", "root"]
    for k in spec.update_root_pubkeys:
        u_draft.extend(["--root-key", k])
    u_draft.extend(["--root-threshold", str(spec.update_root_threshold)])
    for k in spec.update_release_pubkeys:
        u_draft.extend(["--release-key", k])
    u_draft.extend(
        [
            "--release-threshold", str(spec.update_release_threshold),
            "--valid-days", str(spec.root_valid_days),
            "--out", "update-root.draft",
        ]
    )

    u_merge = ["cargo", "run", "-q", "-p", "xtask", "--", "release", "merge"]
    for idx in range(spec.update_root_threshold):
        u_merge.extend(["--in", f"update-root.holder{idx + 1}.part"])
    u_merge.extend(["--out", "update-root.signed.json"])

    ext_thresh = spec.pack_extension_threshold or spec.pack_base_threshold
    p_draft = [
        "pmev-pack", "root", "pack-root.draft",
        str(spec.pack_root_version),
        str(spec.pack_base_threshold),
        str(ext_thresh),
    ]
    for k in spec.pack_base_pubkeys:
        p_draft.append(f"base={k}")
    for k in spec.pack_extension_pubkeys:
        p_draft.append(f"extension={k}")

    p_merge = ["pmev-pack", "merge", "roots", "-"]
    for idx in range(spec.pack_base_threshold):
        p_merge.append(f"from-holder{idx + 1}")

    return CeremonyPlan(
        update_root_draft_cmd=tuple(u_draft),
        update_root_merge_cmd=tuple(u_merge),
        pack_root_draft_cmd=tuple(p_draft),
        pack_root_merge_cmd=tuple(p_merge),
    )
