"""Run only four JSON commands on the isolated, pinned Agent-Reach interpreter."""
from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
from contextlib import suppress
from pathlib import Path
from threading import Thread
from time import monotonic

from .types import Action, Cancelled, Channel, Item, ReachFailure, public_url

_BACKENDS = {
    ("github", "search"): "github-api", ("github", "read"): "github-api",
    ("web", "search"): "exa", ("web", "read"): "jina",
}
MAX_OUTPUT = 1_048_576
_UPSTREAM_ERRORS = frozenset({
    "RATE_LIMITED", "TIMEOUT", "UPSTREAM_BROKEN", "NEED_SETUP", "NEED_LOGIN",
    "BAD_INPUT", "NOT_FOUND", "PLATFORM_BLOCKED", "BUSY",
})


def child_environment(directory: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME",
                "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "TEMP", "TMP", "TMPDIR"):
        env[key] = str(directory)
    env.update(AGENT_REACH_HOME=str(directory / "reach"), PATH=os.defpath,
               LANG="C.UTF-8", LC_ALL="C.UTF-8", NO_PROXY="*", PYTHONUTF8="1")
    return env


def cli_argv(python: str, channel: Channel, action: Action, target: str, timeout: float) -> list[str]:
    backend = _BACKENDS.get((channel, action))
    if not backend or not math.isfinite(timeout) or not 0 < timeout <= 15:
        raise ValueError("Unsupported Agent-Reach command or timeout")
    if not target or len(target) > 1200 or any(ord(c) < 32 or ord(c) == 127 for c in target):
        raise ValueError("Invalid lookup argument")
    if action == "read":
        url = public_url(target)
        if url is None or (channel == "github") != url.startswith("https://github.com/"):
            raise ValueError("Invalid public target")
        target = url
    argv = [python, "-I", "-m", "agent_reach.cli", channel, action,
            "--backend", backend, "--timeout", f"{timeout:.3f}"]
    if action == "search":
        argv += ["--limit", "5"]
    return [*argv, "--", target]


def decode_response(data: bytes, code: int, channel: Channel, action: Action) -> list[Item]:
    try:
        obj = json.loads(data)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ReachFailure("INVALID_RESPONSE") from None
    if (not isinstance(obj, dict) or type(obj.get("schema_version")) is not int
            or obj["schema_version"] != 1 or obj.get("channel") != channel or obj.get("action") != action):
        raise ReachFailure("INVALID_RESPONSE")
    if obj.get("ok") is False and isinstance(obj.get("error"), dict):
        error = obj["error"].get("code")
        raise ReachFailure(error if isinstance(error, str) and error in _UPSTREAM_ERRORS else "UPSTREAM_BROKEN")
    if (code != 0 or obj.get("ok") is not True or obj.get("error") is not None
            or obj.get("backend") != _BACKENDS[(channel, action)] or not isinstance(obj.get("items"), list)
            or any(not isinstance(item, dict) for item in obj["items"])):
        raise ReachFailure("INVALID_RESPONSE")
    if channel == "web" and action == "read" and any(
        str(item.get("title", "")).strip().casefold() in {
            "vercel security checkpoint", "just a moment...", "access denied", "attention required! | cloudflare"
        } for item in obj["items"]
    ):
        raise ReachFailure("PLATFORM_BLOCKED")
    return obj["items"][:5]


def _configured_python() -> str:
    override = os.environ.get("PAPER_ASSISTANT_AGENT_REACH_PYTHON")
    if override:
        return override
    if os.name == "nt":
        repo = Path(__file__).resolve().parents[4]
        return str(repo / ".dev" / "agent-reach" / "Scripts" / "python.exe")
    return "/opt/agent-reach/bin/python"


class AgentReachClient:
    def __init__(self, python: str | None = None, *, temp_root: Path | None = None) -> None:
        self.python = python or _configured_python()
        self.temp_root = temp_root
        if self.temp_root is None and os.name == "nt":
            self.temp_root = Path(os.environ.get("DATA_DIR", "data")).resolve() / "reach-private"

    def call(self, channel: Channel, action: Action, target: str, *,
             timeout: float, cancelled: Cancelled) -> list[Item]:
        deadline = monotonic() + timeout
        if cancelled():
            raise ReachFailure("CANCELLED")
        if not Path(self.python).is_absolute() or not Path(self.python).is_file():
            raise ReachFailure("NEED_SETUP")
        argv = cli_argv(self.python, channel, action, target, timeout)
        if self.temp_root is not None:
            self.temp_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="paper-reach-", dir=self.temp_root) as private:
            try:
                process = subprocess.Popen(
                    argv, cwd=private, env=child_environment(Path(private)), stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                raise ReachFailure("NEED_SETUP") from None
            with process:
                assert process.stdout is not None
                output: list[bytes] = []
                stream = process.stdout

                def read_output() -> None:
                    output.append(stream.read(MAX_OUTPUT + 1))

                reader = Thread(target=read_output, daemon=True)
                reader.start()
                try:
                    while process.poll() is None:
                        if cancelled():
                            raise ReachFailure("CANCELLED")
                        if monotonic() >= deadline:
                            raise ReachFailure("TIMEOUT")
                        if output and len(output[0]) > MAX_OUTPUT:
                            raise ReachFailure("OUTPUT_LIMIT")
                        with suppress(subprocess.TimeoutExpired):
                            process.wait(timeout=min(.1, max(.001, deadline - monotonic())))
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                    reader.join()
                if not output or len(output[0]) > MAX_OUTPUT:
                    raise ReachFailure("OUTPUT_LIMIT")
                if not output[0] and process.returncode:
                    raise ReachFailure("INVALID_RESPONSE")
                return decode_response(output[0], process.returncode, channel, action)

