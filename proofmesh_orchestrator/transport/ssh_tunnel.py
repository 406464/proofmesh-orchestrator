"""Dual-mode TransportSession: automatic SSH local port-forwarding vs. colocated loopback."""

from __future__ import annotations

from pathlib import Path
import socket
import subprocess
import tempfile
import time

from ..config import EndpointBinding, SshHopConfig, TransportProfile, redact_secrets
from .http_pool import HttpEndpointClient


def _allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_tcp_ready(port: int, proc: subprocess.Popen, timeout_secs: float) -> None:
    deadline = time.monotonic() + timeout_secs
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stderr = (proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else "").strip()
            raise RuntimeError(redact_secrets(f"ssh tunnel exited early (rc={proc.returncode}): {stderr[:300]}"))
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.08)
    raise TimeoutError(f"timed out waiting for local SSH tunnel port 127.0.0.1:{port}")


class SshTunnelSession:
    """Manages a single `ssh -N -L` multiplex process with an isolated empty ssh_config.

    Uses a dedicated temporary empty config file instead of `-F /dev/null` so container
    environments where `/dev/null` was replaced by a regular file never corrupt `ssh`.
    """

    def __init__(self, ssh_cfg: SshHopConfig, bindings: dict[str, EndpointBinding]) -> None:
        ssh_cfg.validate()
        self.ssh_cfg = ssh_cfg
        self.bindings = bindings
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self.local_urls: dict[str, str] = {}

    def start(self) -> dict[str, str]:
        if self._proc is not None:
            return self.local_urls
        self._tmpdir = tempfile.TemporaryDirectory(prefix="pm-orch-ssh-")
        td = Path(self._tmpdir.name)
        td.chmod(0o700)
        empty_cfg = td / "empty_ssh_config"
        empty_cfg.write_text("", encoding="utf-8")
        known_hosts = td / "known_hosts"
        known_hosts.write_text("", encoding="utf-8")

        cmd = self.build_ssh_command(empty_cfg=empty_cfg, known_hosts=known_hosts)
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            first_port = int(next(iter(self.local_urls.values())).rsplit(":", 1)[1])
            _wait_tcp_ready(first_port, self._proc, float(self.ssh_cfg.connect_timeout_secs))
        except BaseException:
            self.close()
            raise
        return dict(self.local_urls)

    def build_ssh_command(self, *, empty_cfg: Path, known_hosts: Path) -> list[str]:
        """Construct the exact `ssh -N -L ...` command and populate `self.local_urls`."""
        cmd = [
            "ssh",
            "-F", str(empty_cfg),
            "-N",
            "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", f"ConnectTimeout={self.ssh_cfg.connect_timeout_secs}",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={known_hosts}",
            "-p", str(self.ssh_cfg.port),
        ]
        if self.ssh_cfg.identity_file:
            cmd.extend(["-o", "IdentitiesOnly=yes", "-i", self.ssh_cfg.identity_file])
        if self.ssh_cfg.jump_host:
            cmd.extend(["-J", self.ssh_cfg.jump_host])

        self.local_urls.clear()
        for name, binding in self.bindings.items():
            lport = binding.local_port if binding.local_port > 0 else _allocate_loopback_port()
            cmd.extend(["-L", f"127.0.0.1:{lport}:{binding.remote_host}:{binding.remote_port}"])
            self.local_urls[name] = f"http://127.0.0.1:{lport}"

        cmd.append(f"{self.ssh_cfg.user}@{self.ssh_cfg.host}")
        return cmd

    def close(self) -> None:
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=1.0)
            if self._proc.stderr:
                self._proc.stderr.close()
            self._proc = None
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None


class TransportSession:
    """Mode-agnostic session factory used by all ProofMesh-Orchestrator domain engines."""

    def __init__(self, profile: TransportProfile) -> None:
        profile.validate()
        self.profile = profile
        self._ssh_session: SshTunnelSession | None = None
        self._urls: dict[str, str] = {}
        self._clients: dict[tuple[str, str], HttpEndpointClient] = {}

    def __enter__(self) -> TransportSession:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self.profile.mode == "ssh_tunnel":
            assert self.profile.ssh is not None
            self._ssh_session = SshTunnelSession(self.profile.ssh, self.profile.bindings)
            self._urls = self._ssh_session.start()
        else:
            self._urls = {
                name: binding.colocated_base_url()
                for name, binding in self.profile.bindings.items()
            }

    def base_url(self, endpoint_name: str) -> str:
        if not self._urls:
            self.open()
        if endpoint_name not in self._urls:
            raise KeyError(f"unknown endpoint binding: {endpoint_name}")
        return self._urls[endpoint_name]

    def http_client(
        self,
        endpoint_name: str,
        *,
        bearer_token: str | None = None,
        timeout_secs: float = 15.0,
    ) -> HttpEndpointClient:
        url = self.base_url(endpoint_name)
        cache_key = (endpoint_name, bearer_token or "")
        client = self._clients.get(cache_key)
        if client is None:
            client = HttpEndpointClient(url, bearer_token=bearer_token, timeout_secs=timeout_secs)
            self._clients[cache_key] = client
        return client

    def close(self) -> None:
        for client in self._clients.values():
            client.close()
        self._clients.clear()
        if self._ssh_session is not None:
            self._ssh_session.close()
            self._ssh_session = None
        self._urls.clear()
