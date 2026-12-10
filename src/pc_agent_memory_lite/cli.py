"""CLI entry point: stdio-based JSON-RPC 2.0 MCP server for pc_agent_memory_lite.

This module implements the driver ports (stdio-mcp, lesson-submit) and wires up
the driven port adapters (sqlite-fts5, fernet-crypto, partition-gate) into a
production-ready single-binary agent memory system.

All output is strict JSON to satisfy [INV-STDOUT-JSON]. No third-party runtime
imports. Python 3.12+ stdlib only.
"""

from __future__ import annotations

import json
import sqlite3
import sys

from .adapters import (
    MinimalFernetCryptoAdapter,
    PartitionGateAdapter,
    SqliteFTS5Adapter,
)
from .domain import (
    LessonDTO,
    MCPEnvelope,
    MCPType,
    Partition,
    parse_lesson_dto_from_dict,
)
from .ports import (
    FernetCryptoPort,
    LessonSubmitPort,
    PartitionGatePort,
    SqliteFTS5Port,
    StdioMCP,
)

# ---------------------------------------------------------------------------
# StdioMCP implementation (driver port)
# ---------------------------------------------------------------------------


class StdioMCPIO(StdioMCP):
    """Concrete driver port: stdio-based JSON-RPC 2.0 message crossing protocol.

    Reads JSON envelopes from stdin, processes them, and writes JSON responses
    to stdout. Blocks until a complete envelope is received.
    """

    def send(self, envelope: MCPEnvelope) -> None:
        """Send a JSON-RPC 2.0 envelope to stdout.

        The envelope is serialized as a single JSON line followed by a newline.
        """
        raw = envelope.to_json()
        sys.stdout.write(raw + "\n")
        sys.stdout.flush()

    def receive(self) -> MCPEnvelope:
        """Receive a JSON-RPC 2.0 envelope from stdin.

        Blocks until a complete JSON envelope is found on stdin.
        Returns the parsed MCPEnvelope.
        """
        while True:
            line = sys.stdin.readline()
            if not line:
                raise EOFError("stdio MCP: received EOF on stdin")
            line = line.strip()
            if not line:
                continue
            try:
                envelope = MCPEnvelope.from_json(line)
                return envelope
            except (ValueError, json.JSONDecodeError):
                continue


# ---------------------------------------------------------------------------
# LessonSubmit implementation (driver port)
# ---------------------------------------------------------------------------


class LessonSubmitImpl(LessonSubmitPort):
    """Concrete lesson-submit implementation wired with adapters.

    Orchestrates the full flow:
    1. Validate partition gate
    2. Encrypt PII blob via Fernet crypto adapter
    3. Store in SQLite FTS5 via SQL adapter
    """

    def __init__(
        self,
        crypto: FernetCryptoPort,
        fts: SqliteFTS5Port,
        gate: PartitionGatePort,
    ) -> None:
        self._crypto = crypto
        self._fts = fts
        self._gate = gate

    def submit_lesson(self, lesson: LessonDTO) -> bool:
        """Submit a lesson for persistence.

        Full flow:
        1. Partition gate check
        2. Encrypt PII blob
        3. Store in SQLite FTS5
        Returns True if the lesson was accepted and stored.
        """
        # [INV-PARTITION-GATE] Enforce partition isolation
        if not self._gate.can_write(lesson.partition):
            return False

        # [INV-PII-FERNET] Encrypt PII blob via Fernet
        try:
            encrypted_blob = self._crypto.encrypt(lesson.pii_blob)
        except ValueError:
            return False

        # Attach encrypted blob to lesson and store
        lesson_with_encrypted = LessonDTO(
            id=lesson.id,
            title=lesson.title,
            content=lesson.content,
            partition=lesson.partition,
            zar_cents=lesson.zar_cents,
            pii_blob=encrypted_blob,
            ts=lesson.ts,
        )

        # [INV-ZAR-CENTS] Store ZAR cents in SQLite (64-bit integer)
        # [INV-STDFTS5] Store in SQLite FTS5 with full-text search index
        try:
            self._fts.store(lesson_with_encrypted)
        except (sqlite3.Error, OSError, RuntimeError) as e:
            # Log the error to stderr; do not crash the MCP server
            error_env = MCPEnvelope(
                type="error",
                payload={"code": -32000, "message": f"Storage failed: {e}"},
            )
            sys.stderr.write(error_env.to_json() + "\n")
            sys.stderr.flush()
            return False

        return True


# ---------------------------------------------------------------------------
# MCP Message handlers
# ---------------------------------------------------------------------------


def handle_lesson_submit(envelope: MCPEnvelope, submit: LessonSubmitPort) -> MCPEnvelope | None:
    """Handle a lesson-submit MCP message.

    Parses the lesson from the envelope payload, submits it, and returns a response.
    """
    try:
        payload = envelope.payload or {}
        lesson = parse_lesson_dto_from_dict(payload)
        success = submit.submit_lesson(lesson)

        return MCPEnvelope(
            type="lesson-submit-response",
            payload={
                "success": success,
                "message": "Lesson submitted" if success else "Lesson rejected",
            },
        )
    except (ValueError, KeyError, TypeError) as e:
        return MCPEnvelope(
            type="error",
            payload={"code": -32603, "message": f"Failed to submit lesson: {e}"},
        )


def handle_lesson_search(
    envelope: MCPEnvelope,
    fts: SqliteFTS5Port,
    gate: PartitionGatePort,
) -> MCPEnvelope | None:
    """Handle a lesson-search MCP message.

    Query FTS5 for terms and return partition-gated results ranked by relevance.
    """
    try:
        payload = envelope.payload or {}
        term = payload.get("term", "")
        partition_str = payload.get("partition", None)
        partition = Partition.from_str(partition_str) if partition_str else None

        # Search FTS5
        results = fts.search(term, partition)

        # Build response payloads
        result_payloads: list[dict[str, object]] = []
        for lesson, rank in results:
            result_payloads.append(
                {
                    "id": lesson.id,
                    "title": lesson.title,
                    "content": lesson.content,
                    "partition": lesson.partition.to_str(),
                    "zar_cents": lesson.zar_cents,
                    "blind_index": lesson.blind_index(),
                    "ts": lesson.ts,
                    "relevance_rank": rank,
                }
            )

        return MCPEnvelope(
            type="lesson-search-response",
            payload={"results": result_payloads},
        )
    except (ValueError, KeyError, TypeError, sqlite3.Error) as e:
        return MCPEnvelope(
            type="error",
            payload={"code": -32603, "message": f"Search failed: {e}"},
        )


def handle_ping(_envelope: MCPEnvelope) -> MCPEnvelope:
    """Handle a ping MCP message."""
    return MCPEnvelope(type="pong", payload={"pong": True})


# ---------------------------------------------------------------------------
# CLI main loop
# ---------------------------------------------------------------------------


def _create_error_envelope(code: int, message: str) -> MCPEnvelope:
    """Create an error MCP envelope."""
    return MCPEnvelope(type="error", payload={"code": code, "message": message})


def _dispatch_message(
    envelope: MCPEnvelope,
    submit_handler: LessonSubmitPort,
    fts_adapter: SqliteFTS5Port,
    gate_adapter: PartitionGatePort,
    mcp: StdioMCP,
) -> None:
    """Dispatch a message to the appropriate handler and send response."""
    mtype = envelope.type

    if mtype == MCPType.LESSON_SUBMIT:
        response = handle_lesson_submit(envelope, submit_handler)
        if response is not None:
            mcp.send(response)

    elif mtype == MCPType.LESSON_SEARCH:
        response = handle_lesson_search(envelope, fts_adapter, gate_adapter)
        if response is not None:
            mcp.send(response)

    elif mtype == MCPType.PING:
        response = handle_ping(envelope)
        mcp.send(response)

    elif mtype == "shutdown":
        raise KeyboardInterrupt  # Signal to break main loop

    elif mtype in ("notification", ""):
        # No response needed for notifications
        pass

    else:
        # Unknown message type
        response = _create_error_envelope(-32601, f"Unknown method: {mtype}")
        mcp.send(response)


def _initialize_adapters() -> tuple[MinimalFernetCryptoAdapter, SqliteFTS5Adapter, PartitionGateAdapter]:
    """Initialize all adapters."""
    return (
        MinimalFernetCryptoAdapter(),
        SqliteFTS5Adapter(),
        PartitionGateAdapter(),
    )


def _initialize_handlers(
    crypto: MinimalFernetCryptoAdapter,
    fts: SqliteFTS5Adapter,
    gate: PartitionGateAdapter,
) -> tuple[StdioMCPIO, LessonSubmitImpl]:
    """Initialize driver ports."""
    mcp = StdioMCPIO()
    submit_handler = LessonSubmitImpl(crypto, fts, gate)
    return mcp, submit_handler


def _send_startup_notification() -> None:
    """Send startup notification to stdout."""
    sys.stdout.write('{"type": "system", "status": "ready", "version": "2.0"}\n')
    sys.stdout.flush()


def _process_envelope(
    envelope: MCPEnvelope,
    submit_handler: LessonSubmitPort,
    fts_adapter: SqliteFTS5Port,
    gate_adapter: PartitionGateAdapter,
    mcp: StdioMCP,
) -> None:
    """Process a single envelope and send response."""
    try:
        _dispatch_message(envelope, submit_handler, fts_adapter, gate_adapter, mcp)
    except KeyboardInterrupt:
        raise
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, OSError) as e:
        # Unexpected error - send error response and continue
        try:
            err_envelope = _create_error_envelope(-32603, f"Internal error: {e}")
            mcp.send(err_envelope)
        except (OSError, ValueError):
            # If we can't even send the error, give up
            raise KeyboardInterrupt


def main() -> None:
    """Main entry point: stdio JSON-RPC 2.0 MCP server loop.

    Initializes adapters and handles incoming MCP messages from stdio.
    All output is strict JSON to satisfy [INV-STDOUT-JSON].
    """
    crypto_adapter, fts_adapter, gate_adapter = _initialize_adapters()
    mcp, submit_handler = _initialize_handlers(crypto_adapter, fts_adapter, gate_adapter)

    _send_startup_notification()

    # Main loop
    try:
        while True:
            try:
                envelope = mcp.receive()
                _process_envelope(envelope, submit_handler, fts_adapter, gate_adapter, mcp)
            except EOFError:
                break
            except KeyboardInterrupt:
                break
    finally:
        # Ensure FTS adapter is closed on exit
        fts_adapter.close()


if __name__ == "__main__":
    main()