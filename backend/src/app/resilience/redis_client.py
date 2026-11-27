"""Minimal standard-library async RESP2 Redis client (architecture §9, zero extra deps)."""

from __future__ import annotations

import asyncio
import logging
import ssl
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


class RedisUnavailableError(RuntimeError):
    """Raised when Redis cannot be reached or returns a transport/protocol failure."""


@dataclass(frozen=True)
class _ParsedRedisUrl:
    host: str
    port: int
    db: int
    password: str | None
    use_tls: bool


def _parse_redis_url(redis_url: str) -> _ParsedRedisUrl:
    parsed = urlparse(redis_url)
    if parsed.scheme not in {"redis", "rediss"}:
        raise RedisUnavailableError(f"Unsupported Redis URL scheme: {parsed.scheme!r}")
    host = parsed.hostname or "localhost"
    port = parsed.port or 6379
    db_raw = (parsed.path or "/0").lstrip("/")
    db = int(db_raw) if db_raw.isdigit() else 0
    return _ParsedRedisUrl(
        host=host,
        port=port,
        db=db,
        password=parsed.password,
        use_tls=(parsed.scheme == "rediss"),
    )


def _encode_resp_command(parts: tuple[str | float, ...]) -> bytes:
    out = [f"*{len(parts)}\r\n".encode("ascii")]
    for part in parts:
        raw = str(part).encode("utf-8")
        out.append(f"${len(raw)}\r\n".encode("ascii"))
        out.append(raw + b"\r\n")
    return b"".join(out)


async def _read_resp_value(reader: asyncio.StreamReader) -> Any:
    line = await reader.readline()
    if not line:
        raise RedisUnavailableError("Redis closed connection unexpectedly.")
    prefix = chr(line[0])
    payload = line[1:-2]
    if prefix == "+":
        return payload.decode("utf-8", errors="replace")
    if prefix == "-":
        raise RedisUnavailableError(payload.decode("utf-8", errors="replace"))
    if prefix == ":":
        return int(payload)
    if prefix == "$":
        length = int(payload)
        if length == -1:
            return None
        data = await reader.readexactly(length)
        await reader.readexactly(2)  # trailing CRLF
        return data.decode("utf-8", errors="replace")
    if prefix == "*":
        count = int(payload)
        if count == -1:
            return None
        return [await _read_resp_value(reader) for _ in range(count)]
    raise RedisUnavailableError(f"Unexpected RESP prefix: {prefix!r}")


class AsyncRedisClient:
    """Lightweight async RESP2 command client for sliding-window rate limits and cache."""

    def __init__(self, redis_url: str, *, timeout_seconds: float = 1.0) -> None:
        self.redis_url = redis_url
        self.timeout_seconds = timeout_seconds

    async def pipeline(self, commands: list[tuple[str | float, ...]]) -> list[Any]:
        """Execute a short sequence of Redis commands over one connection with strict timeout."""
        if not commands:
            return []
        cfg = _parse_redis_url(self.redis_url)
        ssl_ctx = ssl.create_default_context() if cfg.use_tls else None

        writer: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(self.timeout_seconds):
                reader, writer = await asyncio.open_connection(
                    cfg.host,
                    cfg.port,
                    ssl=ssl_ctx,
                )
                pre_cmds: list[tuple[str | float, ...]] = []
                if cfg.password:
                    pre_cmds.append(("AUTH", cfg.password))
                if cfg.db != 0:
                    pre_cmds.append(("SELECT", cfg.db))

                all_cmds = pre_cmds + commands
                writer.write(b"".join(_encode_resp_command(cmd) for cmd in all_cmds))
                await writer.drain()

                responses = [await _read_resp_value(reader) for _ in all_cmds]
                return responses[len(pre_cmds) :]
        except (OSError, TimeoutError, asyncio.IncompleteReadError, ValueError) as exc:
            raise RedisUnavailableError(str(exc) or type(exc).__name__) from exc
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception as close_exc:  # noqa: BLE001
                    logger.debug("Ignoring Redis socket close error: %s", type(close_exc).__name__)

    async def command(self, *parts: str | float) -> Any:
        """Execute a single Redis command and return its decoded RESP value."""
        results = await self.pipeline([parts])
        return results[0] if results else None
