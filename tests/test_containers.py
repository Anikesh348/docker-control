from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient

from app.docker_service import DockerService
from app.main import app, get_docker_service


class StubDockerService:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.stopped: list[str] = []
        self.logged: list[tuple[str, int]] = []
        self.pulled: list[str] = []
        self.rebuilt: list[str] = []
        self.rebuilt_and_restarted: list[str] = []
        self.deleted: list[str] = []

    def list_containers(self, all_containers: bool = True) -> list[dict[str, object]]:
        assert all_containers is True
        return [
            {
                "id": "abc123",
                "name": "demo",
                "image": "nginx:latest",
                "state": "running",
                "status": "Up 3 minutes",
                "ports": [{"private_port": 80, "public_port": 8080, "type": "tcp"}],
            }
        ]

    def start_container(self, container_id: str) -> None:
        self.started.append(container_id)

    def stop_container(self, container_id: str) -> None:
        self.stopped.append(container_id)

    def restart_container(self, container_id: str) -> None:
        self.started.append(f"restart:{container_id}")

    def delete_container(self, container_id: str) -> None:
        self.deleted.append(container_id)

    def get_container_logs(self, container_id: str, tail: int = 200) -> str:
        self.logged.append((container_id, tail))
        return f"log-line-one for {container_id}\nlog-line-two"

    def stream_container_logs(self, container_id: str, tail: int = 200):
        self.logged.append((container_id, tail))
        yield f"log-line-one for {container_id}\n"
        yield "log-line-two\n"

    def get_container_stats(self, container_id: str) -> dict[str, object]:
        return {
            "cpu_percent": 12.5,
            "memory_usage": 1024,
            "memory_limit": 4096,
            "memory_percent": 25.0,
            "network_rx": 0,
            "network_tx": 0,
            "block_read": 0,
            "block_write": 0,
        }

    def pull_container_image(self, container_id: str) -> dict[str, str]:
        self.pulled.append(container_id)
        return {"container_id": container_id, "image": "nginx:latest"}

    def rebuild_and_restart_container(self, container_id: str) -> dict[str, str]:
        self.rebuilt_and_restarted.append(container_id)
        return {
            "container_id": container_id,
            "old_container_id": "old123",
            "new_container_id": "new456",
            "image": "nginx:latest",
            "affected_services": "demo",
        }

    def rebuild_container(self, container_id: str) -> dict[str, str]:
        self.rebuilt.append(container_id)
        return {
            "container_id": container_id,
            "old_container_id": "old123",
            "new_container_id": "new456",
            "image": "nginx:latest",
            "affected_services": "demo",
        }


@pytest.fixture
def stub_service() -> Generator[StubDockerService, None, None]:
    service = StubDockerService()
    app.dependency_overrides[get_docker_service] = lambda: service
    yield service
    app.dependency_overrides.clear()


def test_list_containers(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.get("/containers")

    assert response.status_code == 200
    assert response.json() == {
        "containers": [
            {
                "id": "abc123",
                "name": "demo",
                "image": "nginx:latest",
                "state": "running",
                "status": "Up 3 minutes",
                "ports": [{"private_port": 80, "public_port": 8080, "type": "tcp"}],
            }
        ]
    }


def test_start_container(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.post("/containers/abc123/start")

    assert response.status_code == 204
    assert stub_service.started == ["abc123"]


def test_stop_container(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.post("/containers/abc123/stop")

    assert response.status_code == 204
    assert stub_service.stopped == ["abc123"]


def test_restart_container(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.post("/containers/abc123/restart")

    assert response.status_code == 204
    assert stub_service.started == ["restart:abc123"]


def test_delete_container(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.post("/containers/abc123/delete")

    assert response.status_code == 204
    assert stub_service.deleted == ["abc123"]


def test_get_container_logs(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.get("/containers/abc123/logs?tail=150")

    assert response.status_code == 200
    assert response.json() == {
        "container_id": "abc123",
        "tail": 150,
        "logs": "log-line-one for abc123\nlog-line-two",
    }
    assert stub_service.logged == [("abc123", 150)]


def test_stream_container_logs(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    with client.stream("GET", "/containers/abc123/logs/stream?tail=150") as response:
        body = response.read().decode("utf-8")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert 'event: log\ndata: {"container_id":"abc123","chunk":"log-line-one for abc123\\n"}' in body
    assert 'event: log\ndata: {"container_id":"abc123","chunk":"log-line-two\\n"}' in body
    assert stub_service.logged == [("abc123", 150)]


def test_pull_latest_container_image(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.post("/containers/abc123/pull-latest")

    assert response.status_code == 200
    assert response.json() == {
        "message": "Pulled latest available image for container.",
        "container_id": "abc123",
        "image": "nginx:latest",
    }
    assert stub_service.pulled == ["abc123"]


def test_rebuild_restart_container(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.post("/containers/abc123/rebuild-restart")

    assert response.status_code == 200
    assert response.json() == {
        "message": "Container rebuilt and restarted on existing port mappings.",
        "container_id": "abc123",
        "old_container_id": "old123",
        "new_container_id": "new456",
        "image": "nginx:latest",
        "affected_services": "demo",
    }
    assert stub_service.rebuilt_and_restarted == ["abc123"]


def test_rebuild_container(stub_service: StubDockerService) -> None:
    client = TestClient(app)

    response = client.post("/containers/abc123/rebuild")

    assert response.status_code == 200
    assert response.json() == {
        "message": "Container rebuilt on existing port mappings.",
        "container_id": "abc123",
        "old_container_id": "old123",
        "new_container_id": "new456",
        "image": "nginx:latest",
        "affected_services": "demo",
    }
    assert stub_service.rebuilt == ["abc123"]


def test_docker_service_finds_related_compose_services_from_labels_and_network_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    service = DockerService(socket_path="/var/run/docker.sock")
    gluetun = {
        "Id": "gluetun-old",
        "Name": "/gluetun",
        "Config": {"Labels": {"com.docker.compose.project": "media", "com.docker.compose.service": "gluetun"}},
        "HostConfig": {"NetworkMode": "media_default"},
    }
    prowlarr = {
        "Id": "prowlarr-old",
        "Name": "/prowlarr",
        "Config": {
            "Labels": {
                "com.docker.compose.project": "media",
                "com.docker.compose.service": "prowlarr",
                "com.docker.compose.depends_on": "gluetun:service_started:false",
            }
        },
        "HostConfig": {"NetworkMode": "container:gluetun-old"},
    }
    unrelated = {
        "Id": "other-old",
        "Name": "/other",
        "Config": {"Labels": {"com.docker.compose.project": "other", "com.docker.compose.service": "other"}},
        "HostConfig": {"NetworkMode": "other_default"},
    }
    by_id = {item["Id"]: item for item in (gluetun, prowlarr, unrelated)}
    monkeypatch.setattr(
        DockerService,
        "list_containers",
        lambda self: [{"id": "gluetun-old"}, {"id": "prowlarr-old"}, {"id": "other-old"}],
    )
    monkeypatch.setattr(DockerService, "_inspect_container", lambda self, container_id: by_id[container_id])

    related_from_dependency = service._find_related_compose_containers(prowlarr)
    related_from_dependent = service._find_related_compose_containers(gluetun)

    assert [service._container_service_name(item) for item in related_from_dependency] == ["gluetun", "prowlarr"]
    assert [service._container_service_name(item) for item in related_from_dependent] == ["gluetun", "prowlarr"]


def test_docker_service_keeps_same_project_different_compose_files_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    service = DockerService(socket_path="/var/run/docker.sock")
    shared_project_labels = {
        "com.docker.compose.project": "media",
    }
    app_web = {
        "Id": "web-old",
        "Name": "/web",
        "Config": {
            "Labels": {
                **shared_project_labels,
                "com.docker.compose.service": "web",
                "com.docker.compose.project.config_files": "/srv/media/docker-compose.yml",
            }
        },
        "HostConfig": {"NetworkMode": "media_default"},
    }
    app_db = {
        "Id": "db-old",
        "Name": "/db",
        "Config": {
            "Labels": {
                **shared_project_labels,
                "com.docker.compose.service": "db",
                "com.docker.compose.project.config_files": "/srv/media/docker-compose.yml",
                "com.docker.compose.depends_on": "web:service_started:false",
            }
        },
        "HostConfig": {"NetworkMode": "media_default"},
    }
    other_worker = {
        "Id": "worker-old",
        "Name": "/worker",
        "Config": {
            "Labels": {
                **shared_project_labels,
                "com.docker.compose.service": "worker",
                "com.docker.compose.project.config_files": "/srv/other/docker-compose.yml",
                "com.docker.compose.depends_on": "web:service_started:false",
            }
        },
        "HostConfig": {"NetworkMode": "media_default"},
    }
    by_id = {item["Id"]: item for item in (app_web, app_db, other_worker)}
    monkeypatch.setattr(
        DockerService,
        "list_containers",
        lambda self: [{"id": "web-old"}, {"id": "db-old"}, {"id": "worker-old"}],
    )
    monkeypatch.setattr(DockerService, "_inspect_container", lambda self, container_id: by_id[container_id])

    related = service._find_related_compose_containers(app_web)

    assert [service._container_service_name(item) for item in related] == ["web", "db"]


def test_docker_service_rewrites_container_network_mode_for_recreated_dependency() -> None:
    payload = DockerService._build_create_payload(
        {
            "Config": {"Image": "lscr.io/linuxserver/prowlarr:latest"},
            "HostConfig": {"NetworkMode": "container:gluetun-old"},
        },
        {"gluetun-old": "gluetun-new"},
    )

    assert payload["HostConfig"]["NetworkMode"] == "container:gluetun-new"


def test_docker_service_preserves_running_state_during_rebuild(monkeypatch: pytest.MonkeyPatch) -> None:
    service = DockerService(socket_path="/var/run/docker.sock")
    details = {
        "Id": "demo-old",
        "Name": "/demo",
        "State": {"Running": True},
        "Config": {"Image": "nginx:latest", "Labels": {}},
        "HostConfig": {"NetworkMode": "default"},
    }
    observed: list[bool] = []
    monkeypatch.setattr(DockerService, "_inspect_container", lambda self, container_id: details)
    monkeypatch.setattr(DockerService, "_find_related_compose_containers", lambda self, target: [target])

    def fake_rebuild(self, container_id: str, start_after: bool) -> dict[str, str]:
        observed.append(start_after)
        return {
            "container_id": container_id,
            "old_container_id": "demo-old",
            "new_container_id": "demo-new",
            "image": "nginx:latest",
        }

    monkeypatch.setattr(DockerService, "_rebuild_single_container", fake_rebuild)

    service.rebuild_container("demo-old")

    assert observed == [True]


def test_docker_service_preserves_network_aliases_during_rebuild() -> None:
    payload = DockerService._build_create_payload(
        {
            "Config": {"Image": "nginx:latest"},
            "HostConfig": {"NetworkMode": "demo_default"},
            "NetworkSettings": {
                "Networks": {
                    "demo_default": {
                        "Aliases": ["web", "demo"],
                        "Links": None,
                        "IPAMConfig": None,
                    }
                }
            },
        }
    )

    assert payload["NetworkingConfig"] == {
        "EndpointsConfig": {"demo_default": {"Aliases": ["web", "demo"]}}
    }


def test_docker_service_retries_with_minimum_supported_version(monkeypatch: pytest.MonkeyPatch) -> None:
    service = DockerService(socket_path="/var/run/docker.sock", api_version="v1.41")
    calls: list[str] = []

    class StubResponse:
        def __init__(self, status: int, reason: str) -> None:
            self.status = status
            self.reason = reason

    def fake_send_request(method: str, request_path: str) -> tuple[StubResponse, bytes]:
        calls.append(request_path)
        if len(calls) == 1:
            return (
                StubResponse(400, "Bad Request"),
                b'{"message":"client version 1.41 is too old. Minimum supported API version is 1.44, please upgrade your client to a newer version"}',
            )
        return (
            StubResponse(200, "OK"),
            b'[{"Id":"abc123","Names":["/demo"],"Image":"nginx:latest","State":"running","Status":"Up 3 minutes","Ports":[]}]',
        )

    monkeypatch.setattr(
        DockerService,
        "_send_request",
        lambda self, method, request_path, body=None: fake_send_request(method, request_path),
    )

    containers = service.list_containers()

    assert calls == ["/v1.41/containers/json?all=true", "/v1.44/containers/json?all=true"]
    assert service.api_version == "v1.44"
    assert containers[0]["name"] == "demo"


def test_docker_service_uses_existing_fallback_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr("app.docker_service.os.path.exists", lambda path: path == "/run/docker.sock")

    service = DockerService(socket_path="/missing/docker.sock")

    assert service.socket_path == "/run/docker.sock"


def test_docker_service_decodes_framed_logs_payload() -> None:
    chunk_one = b"line-one\n"
    chunk_two = b"line-two\n"
    framed_payload = (
        b"\x01\x00\x00\x00" + len(chunk_one).to_bytes(4, byteorder="big") + chunk_one
        + b"\x02\x00\x00\x00" + len(chunk_two).to_bytes(4, byteorder="big") + chunk_two
    )

    decoded = DockerService._decode_logs_payload(framed_payload)

    assert decoded == "line-one\nline-two\n"


def test_docker_service_decodes_framed_logs_stream() -> None:
    chunk_one = b"line-one\n"
    chunk_two = b"line-two\n"
    framed_payload = (
        b"\x01\x00\x00\x00" + len(chunk_one).to_bytes(4, byteorder="big") + chunk_one
        + b"\x02\x00\x00\x00" + len(chunk_two).to_bytes(4, byteorder="big") + chunk_two
    )

    class StubResponse:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload
            self.index = 0

        def read(self, size: int) -> bytes:
            if self.index >= len(self.payload):
                return b""
            chunk = self.payload[self.index : self.index + 5]
            self.index += 5
            return chunk

    decoded = "".join(DockerService._decode_logs_stream(StubResponse(framed_payload)))

    assert decoded == "line-one\nline-two\n"


def test_docker_log_stream_yields_heartbeat_while_socket_is_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StubResponse:
        def __init__(self) -> None:
            self.reads = 0

        def fileno(self) -> int:
            return 1

        def read(self, _size: int) -> bytes:
            self.reads += 1
            return b""

    readiness = iter([([], [], []), ([object()], [], [])])
    monkeypatch.setattr("app.docker_service.select.select", lambda *_args: next(readiness))
    response = StubResponse()
    stream = DockerService._decode_logs_stream(response)

    assert next(stream) == ""
    assert list(stream) == []
    assert response.reads == 1
