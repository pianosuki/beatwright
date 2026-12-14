"""Check the agent eval's stream handling and focused failure report."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from subprocess import CompletedProcess
from types import ModuleType

import pytest


@pytest.fixture
def agent_eval(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    return importlib.import_module("agent_eval")


@pytest.mark.parametrize("exit_code", [0, 3, 4])
def test_document_reads_the_contract_stream(
    agent_eval: ModuleType, tmp_path: Path, exit_code: int
) -> None:
    document = (
        {"ok": False, "error": {"code": "stale_revision"}}
        if exit_code == 4
        else {"ok": True, "data": {"ready": exit_code == 0}}
    )
    stdout, stderr = (
        ("", json.dumps(document))
        if exit_code == 4
        else (
            json.dumps(document),
            "diagnostic",
        )
    )
    result = CompletedProcess(["beatwright"], exit_code, stdout, stderr)
    assert agent_eval.Run(tmp_path).document(result) == document


def test_filtered_task_reports_cli_failure(
    agent_eval: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_init(run: object, *args: str | int | Path) -> CompletedProcess[str]:
        assert isinstance(run, agent_eval.Run)
        assert run.work.is_absolute() and run.work.is_dir()
        assert args[0] == "init"
        run.turns += 1
        return CompletedProcess(list(args), 1, "", "fixture diagnostic")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agent_eval.Run, "cli", fail_init)
    assert agent_eval.main(["--task", "timeline-reader", "--work", ".", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] is False
    (task,) = report["tasks"]
    assert task["task"] == "timeline-reader"
    assert task["turns"] == 1
    (check,) = task["checks"]
    assert check["ok"] is False
    assert "beatwright init" in check["detail"]
    assert "got exit 1" in check["detail"]
    assert "fixture diagnostic" in check["detail"]
