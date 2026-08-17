from __future__ import annotations

import logging
import os
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from threading import Lock
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.docker_service import DockerService
from app.fleet import app_mode
from app.fleet_api import router as fleet_router


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = FastAPI(title="Docker Control Tool", version="1.0.0")

allowed_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3001").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

@app.middleware("http")
async def isolate_runtime_mode(request: Request, call_next):
    mode = app_mode()
    path = request.url.path
    if mode == "agent" and path != "/status" and not path.startswith("/agent/v1/"):
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    if mode == "hub" and (path.startswith("/containers") or path.startswith("/agent/v1/")):
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return await call_next(request)


app.include_router(fleet_router)


def get_docker_service() -> DockerService:
    return DockerService(socket_path=os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock"))


DockerServiceDep = Annotated[DockerService, Depends(get_docker_service)]

_ACTION_LOCKS: dict[str, Lock] = {}
_ACTION_LOCKS_GUARD = Lock()


@contextmanager
def container_action_lock(service: DockerService, container_id: str):
    key = f"{getattr(service, 'socket_path', 'default')}:{container_id}"
    with _ACTION_LOCKS_GUARD:
        lock = _ACTION_LOCKS.setdefault(key, Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another action is already running for this container.",
        )
    try:
        yield
    finally:
        lock.release()


def sse_event(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@app.get("/status")
def get_status() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/containers")
def list_containers(service: DockerServiceDep) -> dict[str, list[dict[str, object]]]:
    try:
        containers = service.list_containers()
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return {"containers": containers}


@app.get("/containers/events")
def stream_containers(service: DockerServiceDep) -> StreamingResponse:
    def read_stats(container_id: str) -> tuple[str, dict[str, object]]:
        stats_service = DockerService(socket_path=service.socket_path, api_version=service.api_version)
        return container_id, stats_service.get_container_stats(container_id)

    def event_generator():
        while True:
            try:
                containers = service.list_containers()
                yield sse_event(
                    "containers",
                    {
                        "containers": containers,
                        "timestamp": time.time(),
                    },
                )

                running_container_ids = [
                    str(container.get("id") or "")
                    for container in containers
                    if container.get("state") == "running" and container.get("id")
                ]
                with ThreadPoolExecutor(max_workers=min(12, max(1, len(running_container_ids)))) as executor:
                    futures = [executor.submit(read_stats, container_id) for container_id in running_container_ids]
                    for future in as_completed(futures):
                        try:
                            container_id, stats = future.result()
                            yield sse_event(
                                "stats",
                                {
                                    "container_id": container_id,
                                    "stats": stats,
                                    "timestamp": time.time(),
                                },
                            )
                        except RuntimeError as exc:
                            yield sse_event("stats-error", {"message": str(exc), "timestamp": time.time()})
            except RuntimeError as exc:
                yield sse_event("error", {"message": str(exc), "timestamp": time.time()})

            time.sleep(2)

    return StreamingResponse(event_generator(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.post("/containers/{container_id}/start", status_code=status.HTTP_204_NO_CONTENT)
def start_container(container_id: str, service: DockerServiceDep) -> Response:
    try:
        with container_action_lock(service, container_id):
            service.start_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/containers/{container_id}/stop", status_code=status.HTTP_204_NO_CONTENT)
def stop_container(container_id: str, service: DockerServiceDep) -> Response:
    try:
        with container_action_lock(service, container_id):
            service.stop_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/containers/{container_id}/restart", status_code=status.HTTP_204_NO_CONTENT)
def restart_container(container_id: str, service: DockerServiceDep) -> Response:
    try:
        with container_action_lock(service, container_id):
            service.restart_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/containers/{container_id}/delete", status_code=status.HTTP_204_NO_CONTENT)
def delete_container(container_id: str, service: DockerServiceDep) -> Response:
    try:
        with container_action_lock(service, container_id):
            service.delete_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/containers/{container_id}/pull-latest")
def pull_latest_container_image(container_id: str, service: DockerServiceDep) -> dict[str, str]:
    try:
        with container_action_lock(service, container_id):
            result = service.pull_container_image(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    return {
        "message": "Pulled latest available image for container.",
        "container_id": result["container_id"],
        "image": result["image"],
    }


@app.post("/containers/{container_id}/rebuild")
def rebuild_container(container_id: str, service: DockerServiceDep) -> dict[str, str]:
    try:
        with container_action_lock(service, container_id):
            result = service.rebuild_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    return {
        "message": "Container rebuilt on existing port mappings.",
        "container_id": result["container_id"],
        "old_container_id": result["old_container_id"],
        "new_container_id": result["new_container_id"],
        "image": result["image"],
        "affected_services": result.get("affected_services", ""),
    }


@app.post("/containers/{container_id}/rebuild-restart")
def rebuild_restart_container(container_id: str, service: DockerServiceDep) -> dict[str, str]:
    try:
        with container_action_lock(service, container_id):
            result = service.rebuild_and_restart_container(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    return {
        "message": "Container rebuilt and restarted on existing port mappings.",
        "container_id": result["container_id"],
        "old_container_id": result["old_container_id"],
        "new_container_id": result["new_container_id"],
        "image": result["image"],
        "affected_services": result.get("affected_services", ""),
    }


@app.get("/containers/{container_id}/stats")
def get_container_stats(container_id: str, service: DockerServiceDep) -> dict[str, object]:
    try:
        stats = service.get_container_stats(container_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return {"container_id": container_id, "stats": stats}


@app.get("/containers/{container_id}/logs")
def get_container_logs(
    container_id: str,
    service: DockerServiceDep,
    tail: int = Query(default=200, ge=1, le=5000),
) -> dict[str, str | int]:
    try:
        logs = service.get_container_logs(container_id, tail=tail)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return {"container_id": container_id, "tail": tail, "logs": logs}


@app.get("/containers/{container_id}/logs/stream")
def stream_container_logs(
    container_id: str,
    service: DockerServiceDep,
    tail: int = Query(default=200, ge=1, le=5000),
) -> StreamingResponse:
    def event_generator():
        try:
            for chunk in service.stream_container_logs(container_id, tail=tail):
                yield sse_event("log", {"container_id": container_id, "chunk": chunk})
        except RuntimeError as exc:
            yield sse_event("error", {"message": str(exc), "container_id": container_id})

    return StreamingResponse(event_generator(), media_type="text/event-stream", headers=SSE_HEADERS)
