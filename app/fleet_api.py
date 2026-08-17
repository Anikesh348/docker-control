from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, suppress
from threading import Lock
from typing import Annotated
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from app.docker_service import DockerService
from app.fleet import (
    AgentClient,
    VALID_ACTIONS,
    VALID_SOURCE_TYPES,
    app_mode,
    env_bool,
    get_agent,
    load_agents,
    local_host,
    verify_agent_token,
)
from app.journal_service import JournalService, journal_command


router = APIRouter()
AgentAuth = Annotated[None, Depends(verify_agent_token)]
SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}
_ACTION_LOCKS: dict[str, Lock] = {}
_ACTION_LOCKS_GUARD = Lock()


def _sse_event(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _docker_enabled() -> bool:
    return env_bool("AGENT_DOCKER_ENABLED", app_mode() == "standalone")


def _journal_enabled() -> bool:
    return env_bool("AGENT_JOURNAL_ENABLED", False)


def _container_control_enabled() -> bool:
    return env_bool("AGENT_CONTAINER_CONTROL", app_mode() == "standalone")


def _local_sources() -> list[dict[str, object]]:
    sources: list[dict[str, object]] = []
    if _docker_enabled():
        capabilities = ["logs", "stats"]
        if _container_control_enabled():
            capabilities.append("control")
        for container in DockerService(socket_path=os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock")).list_containers():
            sources.append({**container, "type": "container", "capabilities": capabilities})
    if _journal_enabled():
        sources.extend(JournalService().list_sources())
    return sources


def _local_status() -> dict[str, object]:
    host = local_host()
    return {
        "status": "ok",
        "id": host["id"],
        "name": host["name"],
        "capabilities": {
            "docker": _docker_enabled(),
            "journal": _journal_enabled(),
            "container_control": _container_control_enabled(),
        },
        "timestamp": time.time(),
    }


def _get_local_logs(source_type: str, source_id: str, tail: int) -> str:
    if source_type == "container" and _docker_enabled():
        _require_known_container(source_id)
        return DockerService(socket_path=os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock")).get_container_logs(source_id, tail)
    if source_type == "journal" and _journal_enabled():
        return JournalService().get_logs(source_id, tail)
    raise RuntimeError("Requested log source is not enabled.")


def _stream_local_logs(source_type: str, source_id: str, tail: int):
    if source_type == "container" and _docker_enabled():
        _require_known_container(source_id)
        yield from DockerService(socket_path=os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock")).stream_container_logs(source_id, tail)
        return
    if source_type == "journal" and _journal_enabled():
        yield from JournalService().stream_logs(source_id, tail)
        return
    raise RuntimeError("Requested log source is not enabled.")


async def _decode_docker_log_chunks(chunks: AsyncIterator[bytes]) -> AsyncIterator[str]:
    buffer = b""
    framed_stream: bool | None = None
    async for chunk in chunks:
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

    if buffer:
        yield buffer.decode("utf-8", errors="replace")


async def _stream_local_logs_async(source_type: str, source_id: str, tail: int) -> AsyncIterator[str]:
    if source_type == "container" and _docker_enabled():
        _require_known_container(source_id)
        socket_path = os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock")
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://docker",
                timeout=httpx.Timeout(15, read=None),
            ) as client:
                async with client.stream(
                    "GET",
                    f"/containers/{quote(source_id, safe='')}/logs",
                    params={
                        "stdout": "true",
                        "stderr": "true",
                        "timestamps": "true",
                        "follow": "true",
                        "tail": tail,
                    },
                ) as response:
                    response.raise_for_status()
                    async for chunk in _decode_docker_log_chunks(response.aiter_bytes()):
                        yield chunk
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Docker log stream failed: {exc}") from exc
        return

    if source_type == "journal" and _journal_enabled():
        JournalService()._require_allowed(source_id)
        process = await asyncio.create_subprocess_exec(
            *journal_command(
                "journalctl",
                "--unit",
                source_id,
                "--lines",
                str(tail),
                "--follow",
                "--output",
                "short-iso-precise",
                "--no-pager",
            ),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            if process.stdout is None:
                raise RuntimeError(f"Unable to stream journal for {source_id}")
            while line := await process.stdout.readline():
                yield line.decode("utf-8", errors="replace")
            return_code = await process.wait()
            if return_code != 0:
                detail = (
                    (await process.stderr.read()).decode("utf-8", errors="replace").strip()
                    if process.stderr
                    else "journalctl returned an error"
                )
                raise RuntimeError(f"Unable to stream journal for {source_id}: {detail}")
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=2)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
        return

    raise RuntimeError("Requested log source is not enabled.")


async def _local_log_events(
    request: Request,
    source_type: str,
    source_id: str,
    tail: int,
) -> AsyncIterator[str]:
    stream = _stream_local_logs_async(source_type, source_id, tail)
    pending: asyncio.Task[str] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(anext(stream))
            done, _ = await asyncio.wait({pending}, timeout=1.0)
            if not done:
                if await request.is_disconnected():
                    return
                yield _sse_event("heartbeat", {"timestamp": time.time()})
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                return
            pending = None
            yield _sse_event("log", {"source_type": source_type, "source_id": source_id, "chunk": chunk})
    except RuntimeError as exc:
        yield _sse_event("error", {"source_type": source_type, "source_id": source_id, "message": str(exc)})
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending
        await stream.aclose()


def _validate_source_type(source_type: str) -> None:
    if source_type not in VALID_SOURCE_TYPES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported source type.")


def _require_known_container(container_id: str) -> None:
    containers = DockerService(socket_path=os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock")).list_containers()
    if not any(container.get("id") == container_id or container.get("name") == container_id for container in containers):
        raise RuntimeError("Container source is not available.")


@contextmanager
def _agent_action_lock(container_id: str):
    with _ACTION_LOCKS_GUARD:
        lock = _ACTION_LOCKS.setdefault(container_id, Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Another action is already running for this container.")
    try:
        yield
    finally:
        lock.release()


@router.get("/agent/v1/status", dependencies=[Depends(verify_agent_token)])
def agent_status() -> dict[str, object]:
    return _local_status()


@router.get("/agent/v1/sources", dependencies=[Depends(verify_agent_token)])
def agent_sources() -> dict[str, object]:
    try:
        return {"sources": _local_sources()}
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.get("/agent/v1/logs", dependencies=[Depends(verify_agent_token)])
def agent_logs(
    source_type: str = Query(),
    source_id: str = Query(min_length=1, max_length=512),
    tail: int = Query(default=200, ge=1, le=5000),
) -> dict[str, object]:
    _validate_source_type(source_type)
    try:
        return {"source_type": source_type, "source_id": source_id, "tail": tail, "logs": _get_local_logs(source_type, source_id, tail)}
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.get("/agent/v1/logs/stream", dependencies=[Depends(verify_agent_token)])
async def agent_log_stream(
    request: Request,
    source_type: str = Query(),
    source_id: str = Query(min_length=1, max_length=512),
    tail: int = Query(default=200, ge=1, le=5000),
) -> StreamingResponse:
    _validate_source_type(source_type)

    return StreamingResponse(
        _local_log_events(request, source_type, source_id, tail),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.get("/agent/v1/containers/{container_id}/stats", dependencies=[Depends(verify_agent_token)])
def agent_container_stats(container_id: str) -> dict[str, object]:
    if not _docker_enabled():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Docker is not enabled.")
    try:
        _require_known_container(container_id)
        stats_payload = DockerService(socket_path=os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock")).get_container_stats(container_id)
        return {"container_id": container_id, "stats": stats_payload}
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.post("/agent/v1/containers/{container_id}/{action}", dependencies=[Depends(verify_agent_token)])
def agent_container_action(container_id: str, action: str) -> Response:
    if action not in VALID_ACTIONS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unsupported container action.")
    if not _docker_enabled() or not _container_control_enabled():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Container control is disabled on this agent.")
    service = DockerService(socket_path=os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock"))
    try:
        _require_known_container(container_id)
        with _agent_action_lock(container_id):
            if action == "start":
                service.start_container(container_id)
                payload: object = None
            elif action == "stop":
                service.stop_container(container_id)
                payload = None
            elif action == "restart":
                service.restart_container(container_id)
                payload = None
            elif action == "delete":
                service.delete_container(container_id)
                payload = None
            elif action == "pull-latest":
                payload = service.pull_container_image(container_id)
            elif action == "rebuild":
                payload = service.rebuild_container(container_id)
            else:
                payload = service.rebuild_and_restart_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    if payload is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return Response(content=json.dumps(payload), media_type="application/json")


@router.get("/fleet/hosts")
def fleet_hosts() -> dict[str, object]:
    if app_mode() != "hub":
        return {"hosts": [_local_status()]}

    agents = load_agents()
    results: dict[str, dict[str, object]] = {}

    def read(agent):
        return agent.id, AgentClient(agent).get_json("/agent/v1/status")

    with ThreadPoolExecutor(max_workers=min(8, len(agents))) as executor:
        futures = {executor.submit(read, agent): agent for agent in agents}
        for future in as_completed(futures):
            agent = futures[future]
            try:
                _, payload = future.result()
                results[agent.id] = {**payload, "id": agent.id, "name": agent.name, "online": True}
            except RuntimeError as exc:
                results[agent.id] = {"id": agent.id, "name": agent.name, "status": "unavailable", "online": False, "message": str(exc)}
    return {"hosts": [results[agent.id] for agent in agents]}


@router.get("/fleet/hosts/{host_id}/sources")
def fleet_sources(host_id: str) -> dict[str, object]:
    if app_mode() != "hub":
        if host_id != local_host()["id"]:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown fleet host.")
        return {"sources": _local_sources()}
    try:
        return AgentClient(get_agent(host_id)).get_json("/agent/v1/sources")
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.get("/fleet/hosts/{host_id}/logs")
def fleet_logs(
    host_id: str,
    source_type: str = Query(),
    source_id: str = Query(min_length=1, max_length=512),
    tail: int = Query(default=200, ge=1, le=5000),
) -> dict[str, object]:
    _validate_source_type(source_type)
    if app_mode() != "hub":
        if host_id != local_host()["id"]:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown fleet host.")
        return {"source_type": source_type, "source_id": source_id, "tail": tail, "logs": _get_local_logs(source_type, source_id, tail)}
    try:
        return AgentClient(get_agent(host_id)).get_json(
            "/agent/v1/logs", {"source_type": source_type, "source_id": source_id, "tail": tail}
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.get("/fleet/hosts/{host_id}/logs/stream")
async def fleet_log_stream(
    request: Request,
    host_id: str,
    source_type: str = Query(),
    source_id: str = Query(min_length=1, max_length=512),
    tail: int = Query(default=200, ge=1, le=5000),
) -> StreamingResponse:
    _validate_source_type(source_type)

    if app_mode() != "hub":
        if host_id != local_host()["id"]:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown fleet host.")

        return StreamingResponse(
            _local_log_events(request, source_type, source_id, tail),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )

    agent = get_agent(host_id)

    async def remote_generate():
        try:
            async for chunk in AgentClient(agent).stream_async(
                "/agent/v1/logs/stream",
                {"source_type": source_type, "source_id": source_id, "tail": tail},
            ):
                if await request.is_disconnected():
                    break
                yield chunk
        except RuntimeError as exc:
            yield _sse_event("error", {"message": str(exc)})

    return StreamingResponse(remote_generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/fleet/hosts/{host_id}/containers/{container_id}/stats")
def fleet_container_stats(host_id: str, container_id: str) -> dict[str, object]:
    if app_mode() != "hub":
        if host_id != local_host()["id"]:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown fleet host.")
        return {"container_id": container_id, "stats": DockerService().get_container_stats(container_id)}
    try:
        return AgentClient(get_agent(host_id)).get_json(f"/agent/v1/containers/{container_id}/stats")
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.post("/fleet/hosts/{host_id}/containers/{container_id}/{action}")
def fleet_container_action(host_id: str, container_id: str, action: str) -> Response:
    if action not in VALID_ACTIONS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unsupported container action.")
    if app_mode() != "hub":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Use the standalone container API for local actions.")
    try:
        response_status, body, content_type = AgentClient(get_agent(host_id)).post(
            f"/agent/v1/containers/{container_id}/{action}"
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return Response(content=body, status_code=response_status, media_type=content_type or None)
