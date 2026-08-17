from __future__ import annotations

import hmac
import json
import os
import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import Header, HTTPException, status


HOST_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
VALID_SOURCE_TYPES = {"container", "journal"}
VALID_ACTIONS = {"start", "stop", "restart", "delete", "pull-latest", "rebuild", "rebuild-restart"}


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def app_mode() -> str:
    mode = os.getenv("DOCKER_CONTROL_MODE", "standalone").strip().lower()
    if mode not in {"standalone", "agent", "hub"}:
        raise RuntimeError("DOCKER_CONTROL_MODE must be standalone, agent, or hub.")
    return mode


def local_host() -> dict[str, object]:
    host_id = os.getenv("AGENT_ID", "local").strip()
    if not HOST_ID_PATTERN.fullmatch(host_id):
        raise RuntimeError("AGENT_ID contains unsupported characters.")
    return {
        "id": host_id,
        "name": os.getenv("AGENT_NAME", host_id).strip() or host_id,
        "url": "local",
        "local": True,
    }


def agent_token() -> str:
    token_file = os.getenv("AGENT_TOKEN_FILE", "").strip()
    if token_file:
        try:
            return Path(token_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return os.getenv("AGENT_TOKEN", "")


def verify_agent_token(authorization: str | None = Header(default=None)) -> None:
    expected = agent_token()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent authentication is not configured.",
        )
    scheme, separator, supplied = (authorization or "").partition(" ")
    if separator != " " or scheme.lower() != "bearer" or not hmac.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid agent credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@dataclass(frozen=True, slots=True)
class AgentConfig:
    id: str
    name: str
    url: str
    token: str

    @classmethod
    def from_dict(cls, value: dict[str, Any], base_dir: Path) -> "AgentConfig":
        agent_id = str(value.get("id", "")).strip()
        name = str(value.get("name") or agent_id).strip()
        url = str(value.get("url", "")).strip().rstrip("/")
        token = str(value.get("token", ""))
        token_file = str(value.get("token_file", "")).strip()
        if token_file:
            path = Path(token_file)
            if not path.is_absolute():
                path = base_dir / path
            token = path.read_text(encoding="utf-8").strip()

        parsed = urlparse(url)
        if not HOST_ID_PATTERN.fullmatch(agent_id):
            raise RuntimeError(f"Invalid fleet agent id: {agent_id!r}")
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise RuntimeError(f"Invalid URL for fleet agent {agent_id!r}.")
        if not token:
            raise RuntimeError(f"Fleet agent {agent_id!r} has no token.")
        return cls(id=agent_id, name=name or agent_id, url=url, token=token)


def load_agents() -> list[AgentConfig]:
    config_path = Path(os.getenv("FLEET_CONFIG_PATH", "/config/agents.json"))
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to load fleet config: {exc}") from exc
    raw_agents = payload.get("agents") if isinstance(payload, dict) else None
    if not isinstance(raw_agents, list) or not raw_agents:
        raise RuntimeError("Fleet config must contain a non-empty agents array.")
    agents = [AgentConfig.from_dict(item, config_path.parent) for item in raw_agents if isinstance(item, dict)]
    if len({agent.id for agent in agents}) != len(agents):
        raise RuntimeError("Fleet agent ids must be unique.")
    return agents


def get_agent(host_id: str) -> AgentConfig:
    for agent in load_agents():
        if agent.id == host_id:
            return agent
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown fleet host.")


class AgentClient:
    def __init__(self, agent: AgentConfig) -> None:
        self.agent = agent
        self.headers = {"Authorization": f"Bearer {agent.token}"}

    def get_json(self, path: str, params: dict[str, object] | None = None) -> dict[str, Any]:
        try:
            response = httpx.get(
                f"{self.agent.url}{path}",
                headers=self.headers,
                params=params,
                timeout=15,
                follow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise RuntimeError("Agent returned an invalid response.")
            return payload
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(f"Agent {self.agent.name} is unavailable: {exc}") from exc

    def post(self, path: str) -> tuple[int, bytes, str]:
        try:
            response = httpx.post(
                f"{self.agent.url}{path}",
                headers=self.headers,
                timeout=120,
                follow_redirects=False,
            )
            return response.status_code, response.content, response.headers.get("content-type", "")
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Agent {self.agent.name} is unavailable: {exc}") from exc

    def stream(self, path: str, params: dict[str, object]) -> Iterator[bytes]:
        try:
            with httpx.stream(
                "GET",
                f"{self.agent.url}{path}",
                headers=self.headers,
                params=params,
                timeout=httpx.Timeout(15, read=None),
                follow_redirects=False,
            ) as response:
                response.raise_for_status()
                yield from response.iter_bytes()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Agent {self.agent.name} stream failed: {exc}") from exc

    async def stream_async(self, path: str, params: dict[str, object]) -> AsyncIterator[bytes]:
        """Stream an agent response without occupying FastAPI's worker pool.

        Cancellation closes both the HTTP response and client, which releases
        the upstream socket as soon as a browser disconnects or changes source.
        """
        try:
            timeout = httpx.Timeout(15, read=None)
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                async with client.stream(
                    "GET",
                    f"{self.agent.url}{path}",
                    headers=self.headers,
                    params=params,
                ) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        yield chunk
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Agent {self.agent.name} stream failed: {exc}") from exc
