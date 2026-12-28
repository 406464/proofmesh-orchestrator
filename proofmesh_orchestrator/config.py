"""Configuration profiles and secret redaction for dual-mode transport."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Literal

TransportMode = Literal["ssh_tunnel", "colocated"]

_PMT_RE = re.compile(r"\bpmt_[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)(Authorization\s*:\s*Bearer\s+)([!-~]+)")


def redact_secrets(text: str) -> str:
    """Strip ProofMesh PATs and Bearer credentials from logs and error messages."""
    redacted = _PMT_RE.sub("pmt_[REDACTED]", text)
    return _BEARER_RE.sub(r"\1[REDACTED]", redacted)


@dataclass(frozen=True)
class SshHopConfig:
    """SSH hop configuration used in experimental `ssh_tunnel` mode."""

    host: str
    port: int = 22
    user: str = "root"
    identity_file: str | None = None
    jump_host: str | None = None
    connect_timeout_secs: int = 8

    def validate(self) -> None:
        if not self.host or any(ch.isspace() for ch in self.host):
            raise ValueError("invalid ssh host")
        if not (1 <= self.port <= 65535):
            raise ValueError("ssh port out of range")
        if not self.user or any(ch.isspace() for ch in self.user):
            raise ValueError("invalid ssh user")


@dataclass(frozen=True)
class EndpointBinding:
    """Logical upstream service endpoint mapped either via SSH -L or local loopback."""

    name: str
    remote_host: str = "127.0.0.1"
    remote_port: int = 8788
    local_port: int = 0  # 0 => allocate ephemeral port in ssh_tunnel mode; in colocated uses remote_port

    def colocated_base_url(self) -> str:
        port = self.local_port if self.local_port > 0 else self.remote_port
        return f"http://{self.remote_host}:{port}"


@dataclass(frozen=True)
class TransportProfile:
    """Unified communication profile switching transparently between SSH and colocated modes."""

    mode: TransportMode = "colocated"
    ssh: SshHopConfig | None = None
    bindings: dict[str, EndpointBinding] = field(
        default_factory=lambda: {
            "pm_host": EndpointBinding("pm_host", "127.0.0.1", 8788),
            "legacy_verifier": EndpointBinding("legacy_verifier", "127.0.0.1", 8791),
            "pmev_shadow": EndpointBinding("pmev_shadow", "127.0.0.1", 8781),
            "pmev_candidate": EndpointBinding("pmev_candidate", "127.0.0.1", 28791),
            "pmev_admin": EndpointBinding("pmev_admin", "127.0.0.1", 29791),
        }
    )
    uds_socket_path: str = "/run/proofmesh/orchestrator.sock"

    def validate(self) -> None:
        if self.mode not in ("ssh_tunnel", "colocated"):
            raise ValueError(f"unsupported transport mode: {self.mode}")
        if self.mode == "ssh_tunnel":
            if self.ssh is None:
                raise ValueError("ssh_tunnel mode requires SshHopConfig")
            self.ssh.validate()
        for key, binding in self.bindings.items():
            if not (1 <= binding.remote_port <= 65535):
                raise ValueError(f"invalid remote_port on binding {key}")

    @classmethod
    def from_json_file(cls, path: Path) -> TransportProfile:
        raw = json.loads(path.read_text(encoding="utf-8"))
        ssh_raw = raw.get("ssh")
        ssh = SshHopConfig(**ssh_raw) if isinstance(ssh_raw, dict) else None
        bindings_raw = raw.get("bindings", {})
        bindings = {
            name: EndpointBinding(name=name, **spec)
            for name, spec in bindings_raw.items()
        }
        profile = cls(
            mode=raw.get("mode", "colocated"),
            ssh=ssh,
            bindings=bindings or cls().bindings,
            uds_socket_path=raw.get("uds_socket_path", "/run/proofmesh/orchestrator.sock"),
        )
        profile.validate()
        return profile
