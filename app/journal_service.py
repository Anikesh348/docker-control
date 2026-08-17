from __future__ import annotations

import os
import selectors
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass


def _configured_units() -> list[str]:
    values = os.getenv("JOURNAL_UNITS", "").split(",")
    return sorted({value.strip() for value in values if value.strip()})


def _use_host_namespaces() -> bool:
    return os.getenv("JOURNAL_NSENTER", "").strip().lower() in {"1", "true", "yes", "on"}


def journal_command(*args: str) -> list[str]:
    command = list(args)
    if _use_host_namespaces():
        return [
            "nsenter",
            "--target",
            "1",
            "--mount",
            "--uts",
            "--ipc",
            "--net",
            "--pid",
            *command,
        ]
    return command


@dataclass(slots=True)
class JournalService:
    units: list[str] | None = None

    def __post_init__(self) -> None:
        self.units = self.units if self.units is not None else _configured_units()

    def list_sources(self) -> list[dict[str, object]]:
        return [self._describe_unit(unit) for unit in self.units or []]

    def get_logs(self, unit: str, tail: int = 200) -> str:
        self._require_allowed(unit)
        result = subprocess.run(
            journal_command(
                "journalctl",
                "--unit",
                unit,
                "--lines",
                str(tail),
                "--output",
                "short-iso-precise",
                "--no-pager",
            ),
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or "journalctl returned an error"
            raise RuntimeError(f"Unable to read journal for {unit}: {detail}")
        return result.stdout

    def stream_logs(self, unit: str, tail: int = 200) -> Iterator[str]:
        self._require_allowed(unit)
        process = subprocess.Popen(
            journal_command(
                "journalctl",
                "--unit",
                unit,
                "--lines",
                str(tail),
                "--follow",
                "--output",
                "short-iso-precise",
                "--no-pager",
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        selector = selectors.DefaultSelector()
        try:
            if process.stdout is None:
                raise RuntimeError(f"Unable to stream journal for {unit}")
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                if not selector.select(timeout=1.0):
                    # Return control to Starlette regularly so a disconnected
                    # SSE consumer can cancel this synchronous generator.
                    yield ""
                    continue
                line = process.stdout.readline()
                if line:
                    yield line
                    continue
                break
            return_code = process.wait(timeout=2)
            if return_code != 0:
                detail = process.stderr.read().strip() if process.stderr else "journalctl returned an error"
                raise RuntimeError(f"Unable to stream journal for {unit}: {detail}")
        finally:
            selector.close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()

    def _describe_unit(self, unit: str) -> dict[str, object]:
        result = subprocess.run(
            journal_command(
                "systemctl",
                "show",
                unit,
                "--property=Id,Description,LoadState,ActiveState,SubState",
                "--no-pager",
            ),
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        properties: dict[str, str] = {}
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                key, separator, value = line.partition("=")
                if separator:
                    properties[key] = value

        active_state = properties.get("ActiveState", "unknown")
        return {
            "id": unit,
            "type": "journal",
            "name": properties.get("Description") or unit,
            "service": unit,
            "state": active_state,
            "status": properties.get("SubState", properties.get("LoadState", "unknown")),
            "capabilities": ["logs"],
        }

    def _require_allowed(self, unit: str) -> None:
        if unit not in (self.units or []):
            raise RuntimeError("Journal source is not allowlisted.")
