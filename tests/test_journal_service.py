from __future__ import annotations

import subprocess

import pytest

from app.journal_service import JournalService


def test_list_sources_normalizes_systemd_state(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout=(
                "Id=demo.service\n"
                "Description=Demo Service\n"
                "LoadState=loaded\n"
                "ActiveState=active\n"
                "SubState=running\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert JournalService(units=["demo.service"]).list_sources() == [
        {
            "id": "demo.service",
            "type": "journal",
            "name": "Demo Service",
            "service": "demo.service",
            "state": "active",
            "status": "running",
            "capabilities": ["logs"],
        }
    ]


def test_get_logs_uses_bounded_journalctl_command(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[str] = []

    def fake_run(command, **kwargs):
        captured.extend(command)
        return subprocess.CompletedProcess(args=command, returncode=0, stdout="one\ntwo\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = JournalService(units=["demo.service"]).get_logs("demo.service", tail=42)
    assert result == "one\ntwo\n"
    assert captured == [
        "journalctl",
        "--unit",
        "demo.service",
        "--lines",
        "42",
        "--output",
        "short-iso-precise",
        "--no-pager",
    ]


def test_get_logs_nsenter_prefixes_host_command(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[str] = []

    def fake_run(command, **kwargs):
        captured.extend(command)
        return subprocess.CompletedProcess(args=command, returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setenv("JOURNAL_NSENTER", "true")
    monkeypatch.setattr(subprocess, "run", fake_run)
    JournalService(units=["demo.service"]).get_logs("demo.service", tail=5)
    assert captured[:8] == [
        "nsenter",
        "--target",
        "1",
        "--mount",
        "--uts",
        "--ipc",
        "--net",
        "--pid",
    ]
    assert captured[8:10] == ["journalctl", "--unit"]
