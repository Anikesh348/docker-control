from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.fleet import AgentClient, AgentConfig, load_agents
from app.fleet_api import _decode_docker_log_chunks, _local_log_events
from app.journal_service import JournalService
from app.main import app


def test_agent_requires_configured_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_TOKEN", raising=False)
    monkeypatch.delenv("AGENT_TOKEN_FILE", raising=False)
    response = TestClient(app).get("/agent/v1/status")
    assert response.status_code == 503


def test_agent_rejects_wrong_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_TOKEN", "correct-token")
    response = TestClient(app).get("/agent/v1/status", headers={"Authorization": "Bearer wrong-token"})
    assert response.status_code == 401


def test_agent_status_reports_read_only_journal_capability(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_TOKEN", "correct-token")
    monkeypatch.setenv("DOCKER_CONTROL_MODE", "agent")
    monkeypatch.setenv("AGENT_ID", "host-one")
    monkeypatch.setenv("AGENT_NAME", "Host One")
    monkeypatch.setenv("AGENT_DOCKER_ENABLED", "false")
    monkeypatch.setenv("AGENT_JOURNAL_ENABLED", "true")
    response = TestClient(app).get(
        "/agent/v1/status",
        headers={"Authorization": "Bearer correct-token"},
    )
    assert response.status_code == 200
    assert response.json()["capabilities"] == {
        "docker": False,
        "journal": True,
        "container_control": False,
    }


def test_agent_mode_hides_legacy_unauthenticated_container_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_CONTROL_MODE", "agent")
    monkeypatch.setenv("AGENT_TOKEN", "correct-token")
    assert TestClient(app).get("/containers").status_code == 404


def test_agent_mode_hides_unauthenticated_fleet_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_CONTROL_MODE", "agent")
    monkeypatch.setenv("AGENT_TOKEN", "correct-token")
    assert TestClient(app).get("/fleet/hosts").status_code == 404


def test_agent_container_control_defaults_to_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_CONTROL_MODE", "agent")
    monkeypatch.setenv("AGENT_TOKEN", "correct-token")
    monkeypatch.setenv("AGENT_DOCKER_ENABLED", "true")
    monkeypatch.delenv("AGENT_CONTAINER_CONTROL", raising=False)
    response = TestClient(app).post(
        "/agent/v1/containers/demo/restart",
        headers={"Authorization": "Bearer correct-token"},
    )
    assert response.status_code == 403


def test_standalone_fleet_exposes_local_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_CONTROL_MODE", "standalone")
    monkeypatch.setenv("AGENT_ID", "local-test")
    monkeypatch.setenv("AGENT_NAME", "Local Test")
    response = TestClient(app).get("/fleet/hosts")
    assert response.status_code == 200
    host = response.json()["hosts"][0]
    assert host["id"] == "local-test"
    assert host["name"] == "Local Test"


def test_load_agents_reads_token_file(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    token_path = tmp_path / "agent.token"
    token_path.write_text("secret-from-file\n", encoding="utf-8")
    config_path = tmp_path / "agents.json"
    config_path.write_text(
        json.dumps(
            {
                "agents": [
                    {
                        "id": "test-host",
                        "name": "Test Host",
                        "url": "http://127.0.0.1:3012",
                        "token_file": token_path.name,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FLEET_CONFIG_PATH", str(config_path))
    assert load_agents() == [
        AgentConfig(id="test-host", name="Test Host", url="http://127.0.0.1:3012", token="secret-from-file")
    ]


def test_journal_service_rejects_non_allowlisted_unit() -> None:
    service = JournalService(units=["allowed.service"])
    with pytest.raises(RuntimeError, match="not allowlisted"):
        service.get_logs("other.service", tail=10)


def test_async_agent_stream_closes_response_when_consumer_disconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class StubResponse:
        def raise_for_status(self) -> None:
            events.append("status")

        async def aiter_bytes(self):
            yield b"first"
            yield b"second"

    class StubStreamContext:
        async def __aenter__(self):
            events.append("response-open")
            return StubResponse()

        async def __aexit__(self, *_args):
            events.append("response-close")

    class StubClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            events.append("client-open")
            return self

        async def __aexit__(self, *_args):
            events.append("client-close")

        def stream(self, *_args, **_kwargs):
            return StubStreamContext()

    monkeypatch.setattr("app.fleet.httpx.AsyncClient", StubClient)
    client = AgentClient(AgentConfig(id="host", name="Host", url="http://agent", token="token"))

    async def consume_once() -> bytes:
        stream = client.stream_async("/agent/v1/logs/stream", {"tail": 10})
        first = await anext(stream)
        await stream.aclose()
        return first

    assert asyncio.run(consume_once()) == b"first"

    assert events == ["client-open", "response-open", "status", "response-close", "client-close"]


def test_async_docker_stream_decoder_handles_split_frames() -> None:
    line_one = b"line-one\n"
    line_two = b"line-two\n"
    payload = (
        b"\x01\x00\x00\x00" + len(line_one).to_bytes(4, "big") + line_one
        + b"\x02\x00\x00\x00" + len(line_two).to_bytes(4, "big") + line_two
    )

    async def decode() -> list[str]:
        async def chunks():
            for index in range(0, len(payload), 5):
                yield payload[index : index + 5]

        return [chunk async for chunk in _decode_docker_log_chunks(chunks())]

    assert "".join(asyncio.run(decode())) == "line-one\nline-two\n"


def test_local_log_events_heartbeat_then_close_on_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StubRequest:
        checks = 0

        async def is_disconnected(self) -> bool:
            self.checks += 1
            return self.checks > 1

    async def idle_stream(*_args):
        await asyncio.Event().wait()
        yield "unreachable"

    async def immediate_timeout(tasks, **_kwargs):
        return set(), set(tasks)

    monkeypatch.setattr("app.fleet_api._stream_local_logs_async", idle_stream)
    monkeypatch.setattr("app.fleet_api.asyncio.wait", immediate_timeout)

    async def collect() -> list[str]:
        return [event async for event in _local_log_events(StubRequest(), "journal", "demo.service", 1)]

    events = asyncio.run(collect())
    assert len(events) == 1
    assert events[0].startswith("event: heartbeat\n")
