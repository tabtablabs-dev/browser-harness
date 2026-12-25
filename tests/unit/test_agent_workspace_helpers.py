"""Regression tests for the repository CloakBrowser helper workspace."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace


def _load_agent_helpers() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "agent-workspace" / "agent_helpers.py"
    spec = importlib.util.spec_from_file_location("browser_harness_agent_workspace", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generated_runner_uses_async_playwright_transport() -> None:
    helpers = _load_agent_helpers()

    source = helpers._async_runner_source()

    assert "launch_persistent_context_async" in source
    assert "await stop.wait()" in source
    assert "launch_persistent_context(" not in source
    assert "time.sleep(" not in source


def test_start_cloakbrowser_records_stable_harness_and_pinned_runtime(
    monkeypatch,
    tmp_path: Path,
) -> None:
    helpers = _load_agent_helpers()
    popen_calls: list[dict[str, object]] = []

    class FakeProcess:
        pid = 4242
        returncode = None

        def poll(self):
            return None

        def terminate(self) -> None:
            raise AssertionError("successful launch must not terminate the runner")

    def fake_popen(command, **kwargs):
        popen_calls.append({"command": command, **kwargs})
        return FakeProcess()

    monkeypatch.setenv("CLOAKBROWSER_HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(
        helpers.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(helpers.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        helpers,
        "_wait_for_cdp_http",
        lambda *_args, **_kwargs: "ws://127.0.0.1/devtools/browser/test",
    )

    state = helpers.start_cloakbrowser(
        "personal",
        profile_dir=str(tmp_path / "profiles" / "personal"),
        port=56556,
        python_cmd=["python-test"],
    )

    assert state["harness_name"] == "browser-personal"
    assert json.loads(Path(state["state_path"]).read_text())["pid"] == 4242
    assert popen_calls[0]["env"]["CLOAKBROWSER_AUTO_UPDATE"] == "false"
    assert "launch_persistent_context_async" in Path(state["runner_path"]).read_text()


def test_ensure_harness_fallback_uses_latest_stdin_cli(
    monkeypatch,
) -> None:
    import builtins

    helpers = _load_agent_helpers()
    calls: list[dict[str, object]] = []
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "browser_harness.admin":
            raise ModuleNotFoundError(name)
        return real_import(name, globals, locals, fromlist, level)

    def fake_run(command, **kwargs):
        calls.append({"command": command, **kwargs})
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr(helpers.shutil, "which", lambda _name: "/bin/browser-harness")
    monkeypatch.setattr(helpers.subprocess, "run", fake_run)

    helpers._ensure_harness_daemon(
        "browser-personal",
        "http://127.0.0.1:56556",
    )

    assert calls[0]["command"] == ["/bin/browser-harness"]
    assert calls[0]["input"] == "print(page_info())"
    assert calls[0]["env"]["BU_NAME"] == "browser-personal"
    assert calls[0]["env"]["BU_CDP_URL"] == "http://127.0.0.1:56556"


def test_stop_cloakbrowser_uses_harness_name_from_state(
    monkeypatch,
    tmp_path: Path,
) -> None:
    helpers = _load_agent_helpers()
    stopped: list[str] = []
    monkeypatch.setenv("CLOAKBROWSER_HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(helpers, "_stop_harness_daemon", stopped.append)

    state_path = tmp_path / "personal.json"
    state_path.write_text(
        json.dumps(
            {
                "name": "personal",
                "pid": 0,
                "harness_name": "browser-personal",
                "profile_dir": str(tmp_path / "profiles" / "personal"),
            }
        )
    )

    result = helpers.stop_cloakbrowser("personal")

    assert stopped == ["browser-personal"]
    assert result["status"] == "already_stopped"
    assert result["stopped"] is True
    assert not state_path.exists()
