"""Минимальный клиент MCP поверх stdio.

Запускает MCP-сервер как дочерний процесс и вызывает его инструменты. Нужен,
чтобы выгружать данные скриптом, не пропуская выгрузки атлетов через диалог
с агентом. Только стандартная библиотека Python.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
from typing import IO, Any, Coroutine

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "athlete-summary", "version": "1.0"}
LINE_LIMIT = 64 * 1024 * 1024  # ответ инструмента приходит одной строкой JSON


class McpError(Exception):
    """Сервер MCP недоступен, не запустился или не ответил."""


class McpToolError(McpError):
    """Сервер работает, но инструмент вернул ошибку: нет авторизации, неверный аргумент и т. п."""


def _check_command(command: list[str]) -> None:
    # Сервер запускается напрямую, без оболочки: команда — только список строк.
    if not command or not all(isinstance(part, str) and part for part in command):
        raise McpError("Команда запуска MCP-сервера должна быть непустым списком строк.")


class McpClient:
    """Контекст-менеджер: `with McpClient(["tp-mcp", "serve"]) as mcp: mcp.call(...)`.

    Общение с сервером идёт в собственном потоке с циклом событий, поэтому
    методами клиента можно пользоваться из обычного синхронного кода.
    """

    def __init__(self, command: list[str], timeout: float = 120.0) -> None:
        _check_command(command)
        self._command = command
        self._timeout = timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._stderr: IO[str] | None = None
        self._next_id = 0

    # -- жизненный цикл ------------------------------------------------------

    def __enter__(self) -> "McpClient":
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        try:
            self._run(self._connect())
        except BaseException:
            self._run(self._disconnect(), ignore_errors=True)
            self._stop_loop()
            raise
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Остановить сервер. Ошибки при закрытии не мешают работе и игнорируются."""
        self._run(self._disconnect(), ignore_errors=True)
        self._stop_loop()

    # -- публичные методы ----------------------------------------------------

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> Any:
        """Вызвать инструмент и вернуть разобранный JSON (или текст, если ответ не JSON)."""
        return self._run(self._call(tool, arguments or {}))

    def list_tools(self) -> list[dict[str, Any]]:
        """Список инструментов сервера с их схемами — для проверки запуска."""
        result = self._run(self._request("tools/list", {}))
        return result.get("tools", []) if isinstance(result, dict) else []

    # -- связь с сервером: только в потоке цикла событий ----------------------

    async def _connect(self) -> None:
        self._stderr = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        try:
            self._process = await asyncio.create_subprocess_exec(
                self._command[0], *self._command[1:],
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=self._stderr,
                limit=LINE_LIMIT,
            )
        except OSError as exc:
            raise McpError(f"Не удалось запустить MCP-сервер «{self._command[0]}»: {exc}") from exc
        try:
            await self._request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": CLIENT_INFO,
                },
            )
            await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            await self._disconnect()
            raise

    async def _disconnect(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            await asyncio.wait_for(process.wait(), timeout=5)
        except (OSError, asyncio.TimeoutError):
            process.kill()
            await process.wait()

    async def _call(self, tool: str, arguments: dict[str, Any]) -> Any:
        result = await self._request("tools/call", {"name": tool, "arguments": arguments})
        if not isinstance(result, dict):
            raise McpToolError(f"«{tool}»: неожиданный формат ответа.")
        text = "".join(
            part.get("text", "") for part in result.get("content", []) if isinstance(part, dict)
        )
        if result.get("isError"):
            raise McpToolError(f"«{tool}»: {text.strip() or 'инструмент вернул ошибку.'}")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return text
        if isinstance(data, dict) and data.get("isError"):
            raise McpToolError(f"«{tool}»: {data.get('message', 'инструмент вернул ошибку.')}")
        return data

    async def _request(self, method: str, params: dict[str, Any]) -> Any:
        self._next_id += 1
        request_id = self._next_id
        await self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + self._timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpError(f"MCP-сервер не ответил за {self._timeout:g} с на «{method}».")
            line = await self._readline(remaining, method)
            if line is None:
                raise McpError("MCP-сервер завершился, не ответив." + self._stderr_tail())
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if "method" in message:
                # Запрос сервера к клиенту (например, roots/list). Отвечаем «не поддерживается»,
                # иначе сервер может ждать ответа вместо того, чтобы вернуть наш результат.
                if "id" in message:
                    await self._send(
                        {
                            "jsonrpc": "2.0",
                            "id": message["id"],
                            "error": {"code": -32601, "message": "Method not found"},
                        }
                    )
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                detail = message["error"].get("message", "неизвестная ошибка")
                raise McpToolError(f"«{method}»: {detail}")
            return message.get("result")

    async def _readline(self, remaining: float, method: str) -> str | None:
        process = self._process
        if process is None or process.stdout is None:
            raise McpError("MCP-сервер не запущен.")
        try:
            raw = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise McpError(f"MCP-сервер не ответил за {self._timeout:g} с на «{method}».") from exc
        except (OSError, ValueError) as exc:
            raise McpError("Соединение с MCP-сервером оборвалось." + self._stderr_tail()) from exc
        if not raw:
            return None
        return raw.decode("utf-8", errors="replace")

    async def _send(self, message: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise McpError("MCP-сервер не запущен.")
        line = json.dumps(message, ensure_ascii=False) + "\n"
        try:
            process.stdin.write(line.encode("utf-8"))
            await process.stdin.drain()
        except (OSError, RuntimeError) as exc:
            raise McpError("MCP-сервер закрыл соединение." + self._stderr_tail()) from exc

    # -- мост между основным потоком и потоком цикла событий ------------------

    def _run(self, coroutine: Coroutine[Any, Any, Any], ignore_errors: bool = False) -> Any:
        loop = self._loop
        if loop is None:
            coroutine.close()
            if ignore_errors:
                return None
            raise McpError("MCP-сервер не запущен.")
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, loop)
            return future.result()
        except RuntimeError as exc:
            coroutine.close()
            if ignore_errors:
                return None
            raise McpError(f"Не удалось связаться с MCP-сервером: {exc}") from exc
        except (McpError, OSError):
            if ignore_errors:
                return None
            raise

    def _stop_loop(self) -> None:
        loop, self._loop = self._loop, None
        thread, self._thread = self._thread, None
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
            if thread is not None:
                thread.join(timeout=5)
            loop.close()
        stderr, self._stderr = self._stderr, None
        if stderr is not None:
            stderr.close()

    def _stderr_tail(self) -> str:
        stderr = self._stderr
        if stderr is None:
            return ""
        try:
            stderr.flush()
            stderr.seek(0)
            text = stderr.read()[-600:]
        except (OSError, ValueError):
            return ""
        if not text.strip():
            return ""
        return f" Последние строки журнала сервера:\n{text}"
