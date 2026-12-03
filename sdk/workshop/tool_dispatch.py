"""Correlate bounded workshop MCP calls with their owning Flutter process."""

import re
import threading
import uuid
from concurrent.futures import Future, TimeoutError

_CALL_ID = re.compile(r"[a-f0-9]{32}\Z")


class ToolDispatch:
    def __init__(self, emit, timeout=380):
        self._emit = emit
        self._timeout = timeout
        self._lock = threading.Lock()
        self._pending = None
        self._closed = False

    def __call__(self, name, arguments):
        call_id = uuid.uuid4().hex
        future = Future()
        pending = (call_id, future)
        with self._lock:
            if self._closed or self._pending is not None:
                raise ValueError("Workshop tool channel is closed or busy")
            self._pending = pending
        try:
            self._emit({
                "event": "workshop_tool",
                "call_id": call_id,
                "name": name,
                "arguments": arguments,
            })
            return future.result(self._timeout)
        except TimeoutError as error:
            raise ValueError("Flutter did not finish the workshop operation") from error
        finally:
            with self._lock:
                if self._pending is pending:
                    self._pending = None

    def reply(self, payload):
        """Accept replies from Flutter stdin, never from the OpenCode mount."""
        call_id = payload.get("call_id")
        if not isinstance(call_id, str) or not _CALL_ID.fullmatch(call_id):
            return False
        with self._lock:
            if self._pending is None or self._pending[0] != call_id:
                return False
            future = self._pending[1]
            if future.done():
                return False
            error = payload.get("error")
            content = payload.get("content")
            if isinstance(error, str) and error and len(error) <= 8192:
                future.set_exception(ValueError(error))
            elif isinstance(content, list) and 0 < len(content) <= 2:
                future.set_result(content)
            else:
                future.set_exception(ValueError("Invalid Flutter tool result"))
            return True

    def close(self):
        with self._lock:
            self._closed = True
            if self._pending and not self._pending[1].done():
                self._pending[1].set_exception(ValueError("Flutter workshop closed"))
