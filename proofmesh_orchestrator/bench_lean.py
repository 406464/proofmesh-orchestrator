# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Local check of immutable server-selected Lean samples.

The caller must select the complete source from a trusted allowlist. This
adapter has no sandbox and must never execute code from a client.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

_VERSION = "4.36.0"
_LEAN = "lean.exe" if os.name == "nt" else "lean"
_FORBIDDEN = re.compile(
    r"\b(?:sorry|sorryAx|admit|axioms?|unsafe|partial|opaque|native_decide|"
    r"set_option|initialize|builtin_initialize|extern|implemented_by|syntax|"
    r"elab|macro|macro_rules|by_elab|run_\w+|IO|System|Lake)\b|[#\x00]|/-"
)
_OPTIONS = (
    "--stdin", "--json", "-j1", "-M1024", "-DautoImplicit=false",
    "-DmaxHeartbeats=400000", "-DwarningAsError=true",
)


def _executable() -> Path | None:
    home = Path.home() / ".elan"
    override = os.environ.get("PM_BENCH_LEAN")
    path = Path(override) if override is not None else (
        home / "toolchains" / f"leanprover--lean4---v{_VERSION}" / "bin" / _LEAN
    )
    # Never search PATH. Using an elan shim could install a toolchain.
    if not path.is_absolute() or not path.is_file():
        return None
    path = path.resolve()
    if path.name.lower() != _LEAN or path.parent == (home / "bin").resolve():
        return None
    shim = path.with_name("elan.exe" if os.name == "nt" else "elan")
    if shim.exists() and shim.samefile(path):
        return None
    return path


def _run(exe: Path, cwd: str, args: tuple[str, ...], source: bytes = b"") -> subprocess.CompletedProcess:
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    env.update(PATH=str(exe.parent), TEMP=cwd, TMP=cwd, TMPDIR=cwd, LANG="C.UTF-8")
    return subprocess.run(
        [str(exe), *args], cwd=cwd, env=env, input=source, shell=False,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20 if source else 5,
    )


def _inspect(exe: Path | None, cwd: str) -> tuple[str, str]:
    if exe is None:
        return "", "找不到 Lean 4.36.0，请设置 PM_BENCH_LEAN 指向工具链中的 lean 可执行文件。"
    result = _run(exe, cwd, ("--short-version",))
    raw = result.stdout.strip()
    if result.returncode or not re.fullmatch(rb"[0-9]+\.[0-9]+\.[0-9]+", raw):
        return "", "无法识别 Lean 版本。"
    version = raw.decode("ascii")
    return version, "" if version == _VERSION else "本研究台仅支持 Lean 4.36.0。"


def probe() -> dict:
    """Identify the installed compiler without invoking elan."""
    try:
        with tempfile.TemporaryDirectory(prefix="pm-probe-") as cwd:
            version, reason = _inspect(_executable(), cwd)
    except subprocess.TimeoutExpired:
        version, reason = "", "检查 Lean 版本超时。"
    except OSError:
        version, reason = "", "无法启动 Lean 或访问临时工作目录。"
    return {"available": not reason, "version": version, "reason": reason}


def _location(output: bytes) -> str | None:
    # Emit only the first error location, never raw diagnostics or source.
    for line in output.splitlines():
        try:
            error = json.loads(line.decode("utf-8", "ignore").replace("\x00", ""))
            if error["severity"] == "error":
                row, col = int(error["pos"]["line"]), int(error["pos"]["column"]) + 1
                return f"Lean 编译未通过，首个错误在第 {row} 行、第 {col} 列。"
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
    return None


def _failure(output: bytes) -> str:
    return _location(output) or "Lean 运行异常，未获得有效的编译结果。"


def verify(source: str) -> dict:
    """Compile a complete fixed sample. Missing tools never count as success."""
    version = ""

    def result(passed: bool, detail: str, status="error") -> dict:
        return {"passed": passed, "detail": detail, "version": version, "status": status}

    if (not isinstance(source, str) or len(source) > 16_384 or _FORBIDDEN.search(source)
            or not re.search(r"(?m)^[ \t]*(?:theorem|lemma)\s+", source)
            or any(line.strip() != "import Init" for line in source.splitlines()
                   if re.search(r"\bimport\b", line))):
        return result(False, "样例不符合本地研究台的固定定理规则。")
    try:
        with tempfile.TemporaryDirectory(prefix="pm-lean-") as cwd:
            exe = _executable()
            version, reason = _inspect(exe, cwd)
            if reason or exe is None:
                return result(False, reason)
            compiled = _run(exe, cwd, _OPTIONS, source.encode("utf-8"))
            if compiled.returncode:
                diagnostic = _location(compiled.stdout)
                if compiled.returncode == 1 and diagnostic:
                    return result(False, diagnostic, "rejected")
                return result(False, "Lean 运行异常，未取得可用的编译诊断。")
            return result(True, "本机 Lean 编译通过，未签发正式回执。", "passed")
    except subprocess.TimeoutExpired:
        return result(False, "Lean 检查超时，未取得结果。")
    except (OSError, UnicodeError):
        return result(False, "无法运行 Lean 或访问临时工作目录。")
