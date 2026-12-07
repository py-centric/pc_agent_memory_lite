"""Driver and driven ports for pc_agent_memory_lite Hexagonal Architecture.

Driver Ports (initiated by caller):
  - stdio-mcp: Standard input/output message crossing protocol interface
  - lesson-submit: Submit verified engineering lessons for persistence

Driven Ports (consumed by engine):
  - sqlite-fts5: Embedded full-text search adapter
  - fernet-crypto: Fernet encryption service for PII protection
  - partition-gate: OSS/proprietary partition enforcement boundary

Each port is a lightweight Python interface (abstract base class or protocol).
Adapters implement these ports and can be swapped without affecting driver code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from .domain import LessonDTO, MCPEnvelope, Partition

# ---------------------------------------------------------------------------
# Driver Ports
# ---------------------------------------------------------------------------


class StdioMCP(ABC):
    """Driver port: stdio-based Message Crossing Protocol.

    stdio MCP sends/receives JSON-RPC 2.0 envelopes over process stdin/stdout.
    No network daemon required; offline-first, single-binary deployment.
    """

    @abstractmethod
    def send(self, envelope: MCPEnvelope) -> None:
        """Send a JSON-RPC 2.0 envelope to stdout."""
        ...

    @abstractmethod
    def receive(self) -> MCPEnvelope:
        """Receive a JSON-RPC 2.0 envelope from stdin.

        Blocks until a complete envelope is received.
        """
        ...


class LessonSubmitPort(ABC):
    """Driver port: submit a verified engineering lesson for persistence.

    Caller (agent, opencode, kiro-cli) implements this to submit lessons.
    The engine adapts this into storage via the driven ports.
    """

    @abstractmethod
    def submit_lesson(self, lesson: LessonDTO) -> bool:
        """Submit a lesson for persistence.

        Returns True if the lesson was accepted and stored.
        """
        ...


# ---------------------------------------------------------------------------
# Driven Ports
# ---------------------------------------------------------------------------


class SqliteFTS5Port(ABC):
    """Driven port: Embedded SQLite FTS5 full-text search adapter.

    Supports: store lesson, search by full-text terms, partition-gated results,
    relevance-ranked by FTS5 rank info.
    """

    @abstractmethod
    def store(self, lesson: LessonDTO) -> None:
        """Store a lesson in the SQLite FTS5 backend."""
        ...

    @abstractmethod
    def search(
        self, term: str, partition: Partition | None = None
    ) -> list[tuple[LessonDTO, float]]:
        """Search lessons by full-text term.

        Returns list of (LessonDTO, relevance_score) tuples.
        Partition gating is enforced by the caller or this adapter.
        """
        ...


class FernetCryptoPort(ABC):
    """Driven port: Fernet encryption service for PII protection.

    Encrypts PII blobs so they can be stored alongside lessons without
    exposing personal information. Also generates SHA-256 blind indexes
    for searchable encryption without decryption.
    """

    @abstractmethod
    def encrypt(self, pii: bytes) -> bytes:
        """Encrypt PII blob and return Fernet token bytes."""
        ...

    @abstractmethod
    def decrypt(self, token: bytes) -> bytes:
        """Decrypt a Fernet token and return the original PII blob."""
        ...


class PartitionGatePort(ABC):
    """Driven port: OSS/proprietary partition enforcement boundary.

    Blocks cross-partition reads/writes per the security model.
    OSS lessons are freely shareable; proprietary lessons require
    appropriate clearance/decryption.
    """

    @abstractmethod
    def can_read(
        self, partition: Partition, viewer_partition: Partition | None = None
    ) -> bool:
        """Check if a reader at viewer_partition can read a lesson at partition."""
        ...

    @abstractmethod
    def can_write(
        self, partition: Partition, writer_partition: Partition | None = None
    ) -> bool:
        """Check if a writer at writer_partition can write to a lesson at partition."""
        ...


# ---------------------------------------------------------------------------
# Convenience protocol alias for type hints
# ---------------------------------------------------------------------------

#: Type hint for stdio MCP driver port instance
StdioMCPDriver = StdioMCP

#: Type hint for lesson submit driver port instance
LessonSubmitDriver = LessonSubmitPort

#: Type hint for sqlite FTS5 driven port instance
SqliteFTS5Driven = SqliteFTS5Port

#: Type hint for fernet crypto driven port instance
FernetCryptoDriven = FernetCryptoPort

#: Type hint for partition gate driven port instance
PartitionGateDriven = PartitionGatePort