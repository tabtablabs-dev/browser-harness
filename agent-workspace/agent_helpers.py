"""Agent-editable browser helpers.

Add task-specific browser primitives here. Core helpers from browser_harness.helpers
load this file when BH_AGENT_WORKSPACE points at this directory, or when this
repo's default agent-workspace exists.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request
from pathlib import Path
from typing import Any

CLOAKBROWSER_VERSION = "0.5.3"
PLAYWRIGHT_VERSION = "1.59.0"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _cloak_state_dir() -> Path:
    path = Path(
        os.environ.get(
            "CLOAKBROWSER_HARNESS_STATE_DIR",
            Path.home() / ".cloakbrowser" / "browser-harness",
        )
    ).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_name(name: str) -> str:
    safe = "".join(
        character if character.isalnum() or character in "._-" else "_"
        for character in name
    ).strip("._-")
    if not safe:
        raise ValueError("Browser profile name must contain an alphanumeric character")
    return safe


def _stable_harness_name(profile: str) -> str:
    return f"browser-{_safe_name(profile)}"[:64]


def _cloak_state_path(name: str) -> Path:
    return _cloak_state_dir() / f"{_safe_name(name)}.json"


def _wait_for_cdp_http(
    port: int,
    *,
    timeout: float = 60.0,
    process: subprocess.Popen[bytes] | None = None,
) -> str:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(
                f"CloakBrowser runner exited before CDP became ready: exit={process.returncode}"
            )
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json/version", timeout=2
            ) as response:
                data = json.loads(response.read())
            return str(data["webSocketDebuggerUrl"])
        except Exception as exc:  # pragma: no cover - live process timing
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(
        f"CloakBrowser CDP did not become ready on 127.0.0.1:{port}: {last_error}"
    )


def _runner_command_matches(
    pid: int,
    *,
    runner_path: str,
    config_path: str,
) -> bool:
    if pid <= 0:
        return False
    try:
        command = subprocess.check_output(
            ["ps", "-o", "command=", "-p", str(pid)],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(command) and runner_path in command and config_path in command


def _async_runner_source() -> str:
    return textwrap.dedent(
        """
        import asyncio
        import json
        import signal
        import sys
        from pathlib import Path

        from cloakbrowser import launch_persistent_context_async

        config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))


        async def main() -> None:
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    loop.add_signal_handler(sig, stop.set)
                except (NotImplementedError, RuntimeError):
                    signal.signal(
                        sig,
                        lambda *_args: loop.call_soon_threadsafe(stop.set),
                    )

            context = None
            try:
                context = await launch_persistent_context_async(
                    config["profile_dir"],
                    headless=config["headless"],
                    args=config["args"],
                    timezone=config.get("timezone"),
                    locale=config.get("locale"),
                    proxy=config.get("proxy"),
                    humanize=config["humanize"],
                    viewport=None,
                )
                page = context.pages[0] if context.pages else await context.new_page()
                if config.get("url") and config["url"] != "about:blank":
                    await page.goto(config["url"])
                Path(config["ready_path"]).write_text(
                    json.dumps({"ready": True}), encoding="utf-8"
                )
                await stop.wait()
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass


        asyncio.run(main())
        """
    ).lstrip()


def start_cloakbrowser(
    name: str = "default",
    *,
    profile_dir: str | None = None,
    port: int | None = None,
    headless: bool = False,
    fingerprint: str | int | None = None,
    timezone: str | None = None,
    locale: str | None = "en-US",
    proxy: str | None = None,
    humanize: bool = False,
    url: str = "about:blank",
    timeout: float = 90.0,
    python_cmd: list[str] | None = None,
    harness_name: str | None = None,
) -> dict[str, Any]:
    """Start one persistent CloakBrowser owner process for one profile."""
    profile_name = _safe_name(name)
    harness_name = harness_name or _stable_harness_name(profile_name)
    port = int(port or _free_port())
    profile = Path(
        profile_dir or (_cloak_state_dir() / "profiles" / profile_name)
    ).expanduser()
    profile.mkdir(parents=True, exist_ok=True)

    state_path = _cloak_state_path(profile_name)
    log_path = state_path.with_suffix(".log")
    runner_path = state_path.with_suffix(".runner.py")
    config_path = state_path.with_suffix(".config.json")
    ready_path = state_path.with_suffix(".ready.json")

    arguments = [
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
    ]
    if fingerprint is not None:
        arguments.append(f"--fingerprint={fingerprint}")

    runner_path.write_text(_async_runner_source(), encoding="utf-8")
    config_path.write_text(
        json.dumps(
            {
                "profile_dir": str(profile),
                "headless": headless,
                "args": arguments,
                "timezone": timezone,
                "locale": locale,
                "proxy": proxy,
                "humanize": humanize,
                "url": url,
                "ready_path": str(ready_path),
                "harness_name": harness_name,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    ready_path.unlink(missing_ok=True)

    command = list(python_cmd or [sys.executable])
    probe = subprocess.run(
        [*command, "-c", "import cloakbrowser, playwright"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if probe.returncode != 0 and python_cmd is None:
        uv = shutil.which("uv")
        if uv:
            command = [
                uv,
                "run",
                "--with",
                f"cloakbrowser=={CLOAKBROWSER_VERSION}",
                "--with",
                f"playwright=={PLAYWRIGHT_VERSION}",
                "python",
            ]
            probe = subprocess.run(
                [*command, "-c", "import cloakbrowser, playwright"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    if probe.returncode != 0:
        raise RuntimeError(
            "CloakBrowser runtime is unavailable. Install uv or provide python_cmd."
        )

    child_env = os.environ.copy()
    child_env["CLOAKBROWSER_AUTO_UPDATE"] = "false"
    child_env["PYTHONUNBUFFERED"] = "1"

    log = log_path.open("ab")
    try:
        process = subprocess.Popen(
            [*command, str(runner_path), str(config_path)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            env=child_env,
        )
    finally:
        log.close()

    try:
        ws_url = _wait_for_cdp_http(port, timeout=timeout, process=process)
    except Exception:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        raise

    state: dict[str, Any] = {
        "name": profile_name,
        "pid": process.pid,
        "port": port,
        "cdp_url": f"http://127.0.0.1:{port}",
        "ws_url": ws_url,
        "profile_dir": str(profile),
        "state_path": str(state_path),
        "log_path": str(log_path),
        "runner_path": str(runner_path),
        "config_path": str(config_path),
        "ready_path": str(ready_path),
        "harness_name": harness_name,
    }
    state_path.write_text(
        json.dumps(state, indent=2, sort_keys=True), encoding="utf-8"
    )
    return state


def _harness_subprocess_env(
    name: str,
    *,
    cdp_url: str | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "BROWSER_USE_API_KEY",
        "BH_TMP_DIR",
        "BH_RUNTIME_DIR",
        "BH_TMP_DIR_SHARED",
        "BH_RUNTIME_DIR_SHARED",
        "BU_CDP_WS",
    ):
        env.pop(key, None)
    env["BU_NAME"] = name
    env["BH_AGENT_WORKSPACE"] = str(Path(__file__).resolve().parent)
    if cdp_url:
        env["BU_CDP_URL"] = cdp_url
    else:
        env.pop("BU_CDP_URL", None)
    return env


def _stop_harness_daemon(name: str) -> None:
    try:
        from browser_harness.admin import restart_daemon
    except ModuleNotFoundError as exc:
        executable = shutil.which("browser-harness")
        if not executable:
            raise RuntimeError("browser-harness executable is not installed") from exc
        result = subprocess.run(
            [executable, "--reload"],
            env=_harness_subprocess_env(name),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"browser-harness --reload failed: {(result.stderr or '').strip()}"
            ) from exc
        return
    restart_daemon(name)


def _ensure_harness_daemon(name: str, cdp_url: str) -> None:
    try:
        from browser_harness.admin import ensure_daemon
    except ModuleNotFoundError as exc:
        executable = shutil.which("browser-harness")
        if not executable:
            raise RuntimeError("browser-harness executable is not installed") from exc
        result = subprocess.run(
            [executable],
            input="print(page_info())",
            env=_harness_subprocess_env(name, cdp_url=cdp_url),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"browser-harness attach failed: {(result.stderr or '').strip()}"
            ) from exc
        return
    ensure_daemon(name=name, env={"BU_CDP_URL": cdp_url, "BU_NAME": name})


def attach_cloakbrowser(
    name: str = "default",
    *,
    harness_name: str | None = None,
) -> dict[str, Any]:
    """Attach the stable Browser Harness daemon to a running profile."""
    state = json.loads(_cloak_state_path(name).read_text(encoding="utf-8"))
    target_name = harness_name or state.get("harness_name") or _stable_harness_name(name)
    _stop_harness_daemon(str(target_name))
    _ensure_harness_daemon(str(target_name), str(state["cdp_url"]))
    return state


def stop_cloakbrowser(
    name: str = "default",
    *,
    stop_harness_daemon: bool = True,
) -> dict[str, Any]:
    """Stop only the exact harness daemon and browser owner recorded for a profile."""
    state_path = _cloak_state_path(name)
    if not state_path.exists():
        harness_name = _stable_harness_name(name)
        if stop_harness_daemon:
            _stop_harness_daemon(harness_name)
        return {
            "name": name,
            "harness_name": harness_name,
            "stopped": False,
            "reason": "state_missing",
        }

    state = json.loads(state_path.read_text(encoding="utf-8"))
    harness_name = str(
        state.get("harness_name") or _stable_harness_name(str(state.get("name") or name))
    )
    if stop_harness_daemon:
        _stop_harness_daemon(harness_name)

    pid = int(state.get("pid") or 0)
    runner_path = str(state.get("runner_path") or "")
    config_path = str(state.get("config_path") or state_path.with_suffix(".config.json"))
    identity_ok = _runner_command_matches(
        pid, runner_path=runner_path, config_path=config_path
    )
    runner_stopped = False
    status = "already_stopped"

    if identity_ok:
        os.kill(pid, signal.SIGTERM)
        deadline = time.time() + 15
        while time.time() < deadline:
            if not _runner_command_matches(
                pid, runner_path=runner_path, config_path=config_path
            ):
                runner_stopped = True
                status = "stopped"
                break
            time.sleep(0.25)
        else:
            if _runner_command_matches(
                pid, runner_path=runner_path, config_path=config_path
            ):
                os.kill(pid, signal.SIGKILL)
            runner_stopped = True
            status = "force_stopped"
    elif pid > 0:
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, OSError):
            runner_stopped = True
        else:
            status = "pid_identity_mismatch"
    else:
        runner_stopped = True

    if runner_stopped:
        for key in ("ready_path", "config_path", "runner_path"):
            value = state.get(key)
            if value:
                Path(str(value)).unlink(missing_ok=True)
        state_path.unlink(missing_ok=True)

    return {
        "name": state.get("name") or name,
        "pid": pid,
        "harness_name": harness_name,
        "stopped": runner_stopped,
        "status": status,
        "profile_dir": state.get("profile_dir"),
    }
