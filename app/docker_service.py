from __future__ import annotations

import json
import logging
import os
import re
import select
import socket
import time
from dataclasses import dataclass
from http.client import HTTPConnection
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlencode


LOGGER = logging.getLogger(__name__)
VERSION_TOO_OLD_PATTERN = re.compile(
    r"Minimum supported API version is (?P<minimum>\d+\.\d+)",
    re.IGNORECASE,
)


class UnixSocketHTTPConnection(HTTPConnection):
    def __init__(self, socket_path: str) -> None:
        super().__init__("localhost")
        self.socket_path = socket_path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.socket_path)


@dataclass(slots=True)
class RecreateResult:
    service: str
    old_container_id: str
    new_container_id: str
    image: str


@dataclass(slots=True)
class DockerService:
    socket_path: str | None = None
    api_version: str | None = None

    def __post_init__(self) -> None:
        self.socket_path = self._resolve_socket_path(self.socket_path)

    def list_containers(self, all_containers: bool = True) -> list[dict[str, Any]]:
        query = urlencode({"all": str(all_containers).lower()})
        response = self._request("GET", f"/containers/json?{query}")
        return [self._normalize_container(item) for item in response]

    def start_container(self, container_id: str) -> None:
        self._request("POST", f"/containers/{container_id}/start")
        LOGGER.info("container_started id=%s", container_id)

    def stop_container(self, container_id: str) -> None:
        self._request("POST", f"/containers/{container_id}/stop")
        LOGGER.info("container_stopped id=%s", container_id)

    def restart_container(self, container_id: str) -> None:
        self._request("POST", f"/containers/{container_id}/restart")
        LOGGER.info("container_restarted id=%s", container_id)

    def delete_container(self, container_id: str) -> None:
        self._remove_container_force(container_id)
        LOGGER.info("container_deleted id=%s", container_id)

    def get_container_stats(self, container_id: str) -> dict[str, Any]:
        payload = self._request("GET", f"/containers/{container_id}/stats?{urlencode({'stream': 'false'})}")
        if not isinstance(payload, dict):
            raise RuntimeError(f"Unable to read stats for container {container_id}")
        return self._normalize_stats(payload)

    def get_container_logs(self, container_id: str, tail: int = 200) -> str:
        query = urlencode(
            {
                "stdout": "true",
                "stderr": "true",
                "timestamps": "true",
                "tail": str(tail),
            }
        )
        payload = self._request("GET", f"/containers/{container_id}/logs?{query}", expect_json=False)
        if not isinstance(payload, bytes):
            return ""
        return self._decode_logs_payload(payload)

    def stream_container_logs(self, container_id: str, tail: int = 200) -> Iterator[str]:
        query = urlencode(
            {
                "stdout": "true",
                "stderr": "true",
                "timestamps": "true",
                "follow": "true",
                "tail": str(tail),
            }
        )
        yield from self._stream_log_request(f"/containers/{container_id}/logs?{query}")

    def pull_container_image(self, container_id: str) -> dict[str, str]:
        details = self._inspect_container(container_id)
        image_ref = self._extract_image_ref(details)
        self._pull_image_reference(image_ref)
        return {"container_id": container_id, "image": image_ref}

    def rebuild_and_restart_container(self, container_id: str) -> dict[str, str]:
        results = self._rebuild_container_group(container_id, start_after=True)
        primary = self._primary_recreate_result(container_id, results)

        return {
            "container_id": container_id,
            "old_container_id": primary.old_container_id,
            "new_container_id": primary.new_container_id,
            "image": primary.image,
            "affected_services": ",".join(result.service for result in results),
        }

    def rebuild_container(self, container_id: str) -> dict[str, str]:
        # A rebuild should replace the container without surprising the caller by
        # changing its running state. ``None`` means preserve each old state.
        results = self._rebuild_container_group(container_id, start_after=None)
        primary = self._primary_recreate_result(container_id, results)

        return {
            "container_id": container_id,
            "old_container_id": primary.old_container_id,
            "new_container_id": primary.new_container_id,
            "image": primary.image,
            "affected_services": ",".join(result.service for result in results),
        }

    def _rebuild_single_container(self, container_id: str, start_after: bool) -> dict[str, str]:
        details = self._inspect_container(container_id)
        image_ref = self._extract_image_ref(details)
        self._pull_image_reference(image_ref)
        new_container_id = self._recreate_container(details, start_after=start_after)

        return {
            "container_id": container_id,
            "old_container_id": details.get("Id", ""),
            "new_container_id": new_container_id,
            "image": image_ref,
        }

    def _request(
        self,
        method: str,
        path: str,
        expect_json: bool = True,
        body: dict[str, Any] | None = None,
    ) -> Any:
        return self._request_with_version_retry(method, path, expect_json, body)

    def _request_with_version_retry(
        self,
        method: str,
        path: str,
        expect_json: bool,
        body: dict[str, Any] | None,
    ) -> Any:
        response, payload = self._send_request(method, self._build_request_path(path), body)
        minimum_version = self._extract_minimum_api_version(response.status, payload)
        if minimum_version and self.api_version != minimum_version:
            LOGGER.info("docker_api_version_retry from=%s to=%s", self.api_version, minimum_version)
            self.api_version = minimum_version
            response, payload = self._send_request(method, self._build_request_path(path), body)

        return self._decode_response(method, path, response.status, response.reason, payload, expect_json)

    def _send_request(
        self,
        method: str,
        request_path: str,
        body: dict[str, Any] | None = None,
    ) -> tuple[Any, bytes]:
        connection = UnixSocketHTTPConnection(self.socket_path)
        payload = None
        headers: dict[str, str] = {}
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, request_path, body=payload, headers=headers)
            response = connection.getresponse()
            payload = response.read()
        except FileNotFoundError as exc:
            LOGGER.error("docker_socket_missing path=%s", self.socket_path)
            raise RuntimeError("Docker socket is not available.") from exc
        except OSError as exc:
            LOGGER.error("docker_socket_error path=%s error=%s", self.socket_path, exc)
            raise RuntimeError("Failed to communicate with Docker.") from exc
        finally:
            connection.close()

        return response, payload

    def _stream_log_request(self, path: str) -> Iterator[str]:
        connection = UnixSocketHTTPConnection(self.socket_path)
        try:
            connection.request("GET", self._build_request_path(path))
            response = connection.getresponse()
            if response.status < 200 or response.status >= 300:
                payload = response.read()
                raise RuntimeError(
                    f"Docker API request failed with status {response.status}: "
                    f"{payload.decode('utf-8', errors='replace') or response.reason}"
                )

            yield from self._decode_logs_stream(response)
        except FileNotFoundError as exc:
            LOGGER.error("docker_socket_missing path=%s", self.socket_path)
            raise RuntimeError("Docker socket is not available.") from exc
        except OSError as exc:
            LOGGER.error("docker_socket_error path=%s error=%s", self.socket_path, exc)
            raise RuntimeError("Failed to communicate with Docker.") from exc
        finally:
            connection.close()

    def _build_request_path(self, path: str) -> str:
        if self.api_version:
            return f"/{self.api_version}{path}"
        return path

    def _decode_response(
        self,
        method: str,
        path: str,
        status_code: int,
        reason: str,
        payload: bytes,
        expect_json: bool,
    ) -> Any:
        if 200 <= status_code < 300:
            if not payload:
                return None
            if not expect_json:
                return payload
            return json.loads(payload.decode("utf-8"))

        message = payload.decode("utf-8", errors="replace") or reason
        LOGGER.warning(
            "docker_api_error method=%s path=%s status=%s detail=%s",
            method,
            path,
            status_code,
            message,
        )
        raise RuntimeError(f"Docker API request failed with status {status_code}: {message}")

    @staticmethod
    def _extract_minimum_api_version(status_code: int, payload: bytes) -> str | None:
        if status_code != 400:
            return None

        message = payload.decode("utf-8", errors="replace")
        match = VERSION_TOO_OLD_PATTERN.search(message)
        if not match:
            return None
        return f"v{match.group('minimum')}"

    @staticmethod
    def _resolve_socket_path(configured_path: str | None) -> str:
        candidates: list[str] = []
        docker_host = os.getenv("DOCKER_HOST", "").strip()
        if docker_host.startswith("unix://"):
            candidates.append(docker_host.removeprefix("unix://"))
        if configured_path:
            candidates.append(configured_path)
            # Conventional Docker socket paths may be bind-mounted after process
            # startup. Defer their availability check to the request layer.
            if configured_path in ("/var/run/docker.sock", "/run/docker.sock"):
                return configured_path
        candidates.extend(
            candidate
            for candidate in ("/var/run/docker.sock", "/run/docker.sock")
            if candidate not in candidates
        )

        for candidate in candidates:
            if os.path.exists(candidate):
                return candidate

        LOGGER.error("docker_socket_missing candidates=%s", ",".join(candidates))
        raise RuntimeError("Docker socket is not available.")

    @staticmethod
    def _normalize_container(container: dict[str, Any]) -> dict[str, Any]:
        names = [name.lstrip("/") for name in container.get("Names", [])]
        labels = container.get("Labels") or {}
        inferred_project, inferred_service = DockerService._infer_compose_identity(names[0] if names else "")
        compose_service = labels.get("com.docker.compose.service")
        compose_project = labels.get("com.docker.compose.project")
        compose_file = labels.get("com.docker.compose.project.config_files")
        compose_working_dir = labels.get("com.docker.compose.project.working_dir")
        service = compose_service or inferred_service
        project = compose_project or inferred_project
        ports = []
        for port in container.get("Ports", []):
            ports.append(
                {
                    "private_port": port.get("PrivatePort"),
                    "public_port": port.get("PublicPort"),
                    "type": port.get("Type"),
                }
            )
        return {
            "id": container.get("Id"),
            "name": names[0] if names else container.get("Id"),
            "image": container.get("Image"),
            "created": container.get("Created", 0),
            "state": container.get("State"),
            "status": container.get("Status"),
            "service": service or names[0] if names else container.get("Id"),
            "project": project,
            "compose_file": compose_file,
            "compose_working_dir": compose_working_dir,
            "labels": labels,
            "ports": ports,
        }

    @staticmethod
    def _infer_compose_identity(container_name: str) -> tuple[str | None, str]:
        compose_v2_match = re.match(r"(?P<project>.+)-(?P<service>[^-]+)-(?P<index>\d+)$", container_name)
        if compose_v2_match:
            return compose_v2_match.group("project"), compose_v2_match.group("service")

        compose_v1_match = re.match(r"(?P<project>.+)_(?P<service>[^_]+)_(?P<index>\d+)$", container_name)
        if compose_v1_match:
            return compose_v1_match.group("project"), compose_v1_match.group("service")

        return None, container_name

    @staticmethod
    def _normalize_stats(stats: dict[str, Any]) -> dict[str, Any]:
        cpu_stats = stats.get("cpu_stats", {})
        previous_cpu_stats = stats.get("precpu_stats", {})
        cpu_delta = (
            cpu_stats.get("cpu_usage", {}).get("total_usage", 0)
            - previous_cpu_stats.get("cpu_usage", {}).get("total_usage", 0)
        )
        system_delta = cpu_stats.get("system_cpu_usage", 0) - previous_cpu_stats.get("system_cpu_usage", 0)
        online_cpus = cpu_stats.get("online_cpus") or len(cpu_stats.get("cpu_usage", {}).get("percpu_usage", []) or []) or 1
        cpu_percent = 0.0
        if system_delta > 0 and cpu_delta > 0:
            cpu_percent = (cpu_delta / system_delta) * online_cpus * 100.0

        memory_stats = stats.get("memory_stats", {})
        memory_usage = memory_stats.get("usage", 0)
        memory_limit = memory_stats.get("limit", 0)
        memory_percent = (memory_usage / memory_limit * 100.0) if memory_limit else 0.0

        networks = stats.get("networks") or {}
        network_rx = sum(item.get("rx_bytes", 0) for item in networks.values())
        network_tx = sum(item.get("tx_bytes", 0) for item in networks.values())

        block_io = stats.get("blkio_stats", {}).get("io_service_bytes_recursive") or []
        block_read = sum(item.get("value", 0) for item in block_io if item.get("op") == "Read")
        block_write = sum(item.get("value", 0) for item in block_io if item.get("op") == "Write")

        return {
            "cpu_percent": round(cpu_percent, 2),
            "memory_usage": memory_usage,
            "memory_limit": memory_limit,
            "memory_percent": round(memory_percent, 2),
            "network_rx": network_rx,
            "network_tx": network_tx,
            "block_read": block_read,
            "block_write": block_write,
        }

    @staticmethod
    def _decode_logs_payload(payload: bytes) -> str:
        # Docker may wrap logs with 8-byte stream headers for non-TTY containers.
        # Header format: [stream(1), 0, 0, 0, size(4 bytes big-endian)].
        chunks: list[bytes] = []
        index = 0
        while index + 8 <= len(payload):
            header = payload[index : index + 8]
            stream_type = header[0]
            size = int.from_bytes(header[4:8], byteorder="big")
            is_header = stream_type in (1, 2) and header[1:4] == b"\x00\x00\x00"
            if not is_header or index + 8 + size > len(payload):
                break
            chunks.append(payload[index + 8 : index + 8 + size])
            index += 8 + size

        if chunks and index == len(payload):
            return b"".join(chunks).decode("utf-8", errors="replace")
        return payload.decode("utf-8", errors="replace")

    @staticmethod
    def _decode_logs_stream(response: Any) -> Iterator[str]:
        buffer = b""
        framed_stream: bool | None = None
        read_chunk = getattr(response, "read1", response.read)

        while True:
            if hasattr(response, "fileno"):
                try:
                    readable, _, _ = select.select([response], [], [], 1.0)
                except (OSError, ValueError):
                    readable = [response]
                if not readable:
                    # Return control to Starlette regularly so a disconnected
                    # SSE consumer can cancel this synchronous generator.
                    yield ""
                    continue

            chunk = read_chunk(4096)
            if not chunk:
                if buffer:
                    yield buffer.decode("utf-8", errors="replace")
                return

            if framed_stream is False:
                yield chunk.decode("utf-8", errors="replace")
                continue

            buffer += chunk
            if framed_stream is None and len(buffer) >= 8:
                framed_stream = buffer[0] in (1, 2) and buffer[1:4] == b"\x00\x00\x00"
                if not framed_stream:
                    yield buffer.decode("utf-8", errors="replace")
                    buffer = b""
                    continue

            while framed_stream and len(buffer) >= 8:
                size = int.from_bytes(buffer[4:8], byteorder="big")
                frame_end = 8 + size
                if len(buffer) < frame_end:
                    break

                payload = buffer[8:frame_end]
                if payload:
                    yield payload.decode("utf-8", errors="replace")
                buffer = buffer[frame_end:]

    def _inspect_container(self, container_id: str) -> dict[str, Any]:
        response = self._request("GET", f"/containers/{container_id}/json")
        if not isinstance(response, dict):
            raise RuntimeError(f"Unable to inspect container {container_id}")
        return response

    def _rebuild_container_group(self, container_id: str, start_after: bool | None) -> list[RecreateResult]:
        target = self._inspect_container(container_id)
        group = self._find_related_compose_containers(target)
        if len(group) <= 1:
            should_start = bool(target.get("State", {}).get("Running")) if start_after is None else start_after
            result = self._rebuild_single_container(container_id, start_after=should_start)
            return [
                RecreateResult(
                    service=self._container_service_name(target),
                    old_container_id=result["old_container_id"],
                    new_container_id=result["new_container_id"],
                    image=result["image"],
                )
            ]

        ordered_group = self._dependency_order_containers(group)
        old_ids = {str(details.get("Id") or "") for details in ordered_group if details.get("Id")}
        new_ids_by_old_id: dict[str, str] = {}
        results: list[RecreateResult] = []

        for details in ordered_group:
            image_ref = self._extract_image_ref(details)
            self._pull_image_reference(image_ref)

        for details in reversed(ordered_group):
            old_id = str(details.get("Id") or "")
            if old_id and bool(details.get("State", {}).get("Running")):
                self.stop_container(old_id)

        try:
            for details in ordered_group:
                old_id = str(details.get("Id") or "")
                should_start = bool(details.get("State", {}).get("Running")) if start_after is None else start_after
                new_container_id = self._recreate_container(
                    details,
                    start_after=should_start,
                    stop_before_recreate=False,
                    network_mode_replacements=new_ids_by_old_id,
                )
                if old_id:
                    new_ids_by_old_id[old_id] = new_container_id
                results.append(
                    RecreateResult(
                        service=self._container_service_name(details),
                        old_container_id=old_id,
                        new_container_id=new_container_id,
                        image=self._extract_image_ref(details),
                    )
                )
        except Exception:
            self._restart_existing_containers(ordered_group, old_ids)
            raise

        LOGGER.info(
            "container_group_rebuilt target=%s services=%s",
            container_id,
            ",".join(result.service for result in results),
        )
        return results

    def _find_related_compose_containers(self, target: dict[str, Any]) -> list[dict[str, Any]]:
        labels = target.get("Config", {}).get("Labels") or {}
        project = labels.get("com.docker.compose.project")
        target_service = labels.get("com.docker.compose.service")
        if not project or not target_service:
            return [target]

        containers = [self._inspect_container(container["id"]) for container in self.list_containers() if container.get("id")]
        compose_group = [
            details
            for details in containers
            if self._same_compose_project_source(target, details)
        ]
        services = {self._container_service_name(details): details for details in compose_group}
        if target_service not in services:
            return [target]

        edges: dict[str, set[str]] = {service: set() for service in services}
        id_to_service = {
            str(details.get("Id")): service
            for service, details in services.items()
            if details.get("Id")
        }
        for service, details in services.items():
            dependencies = self._container_dependency_services(details, id_to_service)
            edges[service].update(dependency for dependency in dependencies if dependency in services)

        related_services = self._connected_services(target_service, edges)
        return [services[service] for service in related_services if service in services]

    @staticmethod
    def _same_compose_project_source(left: dict[str, Any], right: dict[str, Any]) -> bool:
        left_labels = left.get("Config", {}).get("Labels") or {}
        right_labels = right.get("Config", {}).get("Labels") or {}
        if left_labels.get("com.docker.compose.project") != right_labels.get("com.docker.compose.project"):
            return False

        left_files = DockerService._normalize_compose_file_set(
            left_labels.get("com.docker.compose.project.config_files")
        )
        right_files = DockerService._normalize_compose_file_set(
            right_labels.get("com.docker.compose.project.config_files")
        )
        if left_files or right_files:
            return left_files == right_files

        left_working_dir = left_labels.get("com.docker.compose.project.working_dir")
        right_working_dir = right_labels.get("com.docker.compose.project.working_dir")
        if left_working_dir or right_working_dir:
            return left_working_dir == right_working_dir

        return True

    @staticmethod
    def _normalize_compose_file_set(value: str | None) -> tuple[str, ...]:
        return tuple(item.strip() for item in (value or "").split(",") if item.strip())

    @staticmethod
    def _container_service_name(container_details: dict[str, Any]) -> str:
        labels = container_details.get("Config", {}).get("Labels") or {}
        service = labels.get("com.docker.compose.service")
        if service:
            return service
        return (container_details.get("Name") or container_details.get("Id") or "").lstrip("/")

    @staticmethod
    def _container_dependency_services(container_details: dict[str, Any], id_to_service: dict[str, str]) -> set[str]:
        labels = container_details.get("Config", {}).get("Labels") or {}
        dependencies: set[str] = set()
        for item in (labels.get("com.docker.compose.depends_on") or "").split(","):
            service = item.split(":", 1)[0].strip()
            if service:
                dependencies.add(service)

        network_mode = str(container_details.get("HostConfig", {}).get("NetworkMode") or "")
        if network_mode.startswith("container:"):
            referenced_id = network_mode.removeprefix("container:")
            service = id_to_service.get(referenced_id)
            if service:
                dependencies.add(service)

        return dependencies

    @staticmethod
    def _connected_services(target_service: str, edges: dict[str, set[str]]) -> list[str]:
        related = {target_service}
        changed = True
        while changed:
            changed = False
            for service, dependencies in edges.items():
                if service in related or dependencies & related:
                    before = len(related)
                    related.add(service)
                    related.update(dependencies)
                    changed = changed or len(related) != before
        return [service for service in edges if service in related]

    def _dependency_order_containers(self, containers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        services = {self._container_service_name(details): details for details in containers}
        id_to_service = {
            str(details.get("Id")): service
            for service, details in services.items()
            if details.get("Id")
        }
        dependencies = {
            service: self._container_dependency_services(details, id_to_service) & services.keys()
            for service, details in services.items()
        }
        ordered: list[str] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(service: str) -> None:
            if service in visited:
                return
            if service in visiting:
                return
            visiting.add(service)
            for dependency in sorted(dependencies.get(service, set())):
                visit(dependency)
            visiting.remove(service)
            visited.add(service)
            ordered.append(service)

        for service in services:
            visit(service)
        return [services[service] for service in ordered]

    @staticmethod
    def _primary_recreate_result(container_id: str, results: list[RecreateResult]) -> RecreateResult:
        for result in results:
            if result.old_container_id.startswith(container_id) or container_id.startswith(result.old_container_id[:12]):
                return result
        return results[0]

    @staticmethod
    def _extract_image_ref(container_details: dict[str, Any]) -> str:
        config = container_details.get("Config", {})
        image_ref = config.get("Image")
        if not image_ref:
            raise RuntimeError("Container image reference is not available.")
        return image_ref

    def _pull_image_reference(self, image_ref: str) -> None:
        from_image, tag = self._split_image_reference(image_ref)
        query: dict[str, str] = {"fromImage": from_image}
        if tag:
            query["tag"] = tag
        self._request("POST", f"/images/create?{urlencode(query)}", expect_json=False)
        LOGGER.info("container_image_pulled image=%s", image_ref)

    @staticmethod
    def _split_image_reference(image_ref: str) -> tuple[str, str | None]:
        if "@sha256:" in image_ref:
            return image_ref, None

        last_slash = image_ref.rfind("/")
        last_colon = image_ref.rfind(":")
        if last_colon > last_slash:
            return image_ref[:last_colon], image_ref[last_colon + 1 :]
        return image_ref, None

    def _recreate_container(
        self,
        container_details: dict[str, Any],
        start_after: bool,
        stop_before_recreate: bool = True,
        network_mode_replacements: dict[str, str] | None = None,
    ) -> str:
        old_container_id = container_details.get("Id")
        old_name = (container_details.get("Name") or "").lstrip("/")
        if not old_container_id or not old_name:
            raise RuntimeError("Container identity details are missing.")

        was_running = bool(container_details.get("State", {}).get("Running"))
        create_payload = self._build_create_payload(container_details, network_mode_replacements or {})
        backup_name = f"{old_name}-backup-{int(time.time())}"
        new_container_id: str | None = None

        try:
            if stop_before_recreate and was_running:
                self.stop_container(old_container_id)

            self._request(
                "POST",
                f"/containers/{old_container_id}/rename?{urlencode({'name': backup_name})}",
                expect_json=False,
            )

            created = self._request(
                "POST",
                f"/containers/create?{urlencode({'name': old_name})}",
                body=create_payload,
            )
            if not isinstance(created, dict) or "Id" not in created:
                raise RuntimeError("Docker did not return a new container id.")

            new_container_id = created["Id"]
            if start_after:
                self.start_container(new_container_id)

            self._remove_container_force(old_container_id)
            LOGGER.info(
                "container_recreated old_id=%s new_id=%s name=%s",
                old_container_id,
                new_container_id,
                old_name,
            )
            return new_container_id
        except Exception as exc:
            LOGGER.error("container_recreate_failed container=%s error=%s", old_container_id, exc)
            self._rollback_recreate(
                old_container_id=old_container_id,
                old_name=old_name,
                was_running=was_running,
                new_container_id=new_container_id,
            )
            raise RuntimeError(f"Failed to rebuild and restart container {old_name}: {exc}") from exc

    def _restart_existing_containers(self, containers: list[dict[str, Any]], old_ids: set[str]) -> None:
        for details in containers:
            old_id = str(details.get("Id") or "")
            if old_id in old_ids and bool(details.get("State", {}).get("Running")):
                try:
                    self.start_container(old_id)
                except Exception as exc:  # pragma: no cover - best effort recovery
                    LOGGER.warning("group_rebuild_restart_existing_failed id=%s error=%s", old_id, exc)

    def _rollback_recreate(
        self,
        old_container_id: str,
        old_name: str,
        was_running: bool,
        new_container_id: str | None,
    ) -> None:
        if new_container_id:
            try:
                self._remove_container_force(new_container_id)
            except Exception as exc:  # pragma: no cover - best effort rollback
                LOGGER.warning("rollback_remove_new_container_failed id=%s error=%s", new_container_id, exc)

        try:
            self._request(
                "POST",
                f"/containers/{old_container_id}/rename?{urlencode({'name': old_name})}",
                expect_json=False,
            )
        except Exception as exc:  # pragma: no cover - best effort rollback
            LOGGER.warning("rollback_rename_failed id=%s error=%s", old_container_id, exc)

        if was_running:
            try:
                self.start_container(old_container_id)
            except Exception as exc:  # pragma: no cover - best effort rollback
                LOGGER.warning("rollback_start_failed id=%s error=%s", old_container_id, exc)

    def _remove_container_force(self, container_id: str) -> None:
        self._request(
            "DELETE",
            f"/containers/{container_id}?{urlencode({'force': 'true'})}",
            expect_json=False,
        )

    @staticmethod
    def _build_create_payload(
        container_details: dict[str, Any],
        network_mode_replacements: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        config = container_details.get("Config", {})
        host_config = dict(container_details.get("HostConfig", {}))
        network_mode = str(host_config.get("NetworkMode") or "")
        if network_mode.startswith("container:") and network_mode_replacements:
            referenced_id = network_mode.removeprefix("container:")
            replacement_id = network_mode_replacements.get(referenced_id)
            if replacement_id:
                host_config["NetworkMode"] = f"container:{replacement_id}"

        payload = {
            "Image": config.get("Image"),
            "Cmd": config.get("Cmd"),
            "Entrypoint": config.get("Entrypoint"),
            "Env": config.get("Env"),
            "ExposedPorts": config.get("ExposedPorts"),
            "Labels": config.get("Labels"),
            "WorkingDir": config.get("WorkingDir"),
            "User": config.get("User"),
            "Tty": config.get("Tty"),
            "OpenStdin": config.get("OpenStdin"),
            "StopSignal": config.get("StopSignal"),
            "StopTimeout": config.get("StopTimeout"),
            "HostConfig": host_config,
        }

        endpoints = {}
        for network_name, network in (container_details.get("NetworkSettings", {}).get("Networks") or {}).items():
            endpoint = {
                "Aliases": network.get("Aliases"),
                "Links": network.get("Links"),
                "IPAMConfig": network.get("IPAMConfig"),
            }
            endpoints[network_name] = {key: value for key, value in endpoint.items() if value is not None}

        if endpoints and not network_mode.startswith(("host", "none", "container:")):
            payload["NetworkingConfig"] = {"EndpointsConfig": endpoints}
        return {key: value for key, value in payload.items() if value is not None}
