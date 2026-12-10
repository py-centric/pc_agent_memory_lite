"""Domain models for pc_agent_memory_lite.

Hexagonal Architecture - Domain layer contains pure data models and business invariants.
No third-party imports. Uses Python 3.12+ stdlib only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto


class Partition(Enum):
    """Partition tagging for OSS/Proprietary isolation.

    Enforces strict cross-partition read/write blocking per the POPIA/security model.
    """

    OSS = auto()
    PROPRIETARY = auto()

    @classmethod
    def from_str(cls, s: str) -> Partition:
        """Convert string to Partition enum."""
        mapping: dict[str, Partition] = {"oss": Partition.OSS, "proprietary": Partition.PROPRIETARY}
        if s not in mapping:
            msg = f"Invalid partition: {s!r}. Must be one of {list(mapping.keys())}"
            raise ValueError(msg)
        return mapping[s]

    def to_str(self) -> str:
        """Convert Partition to string."""
        return self.name.lower()


@dataclass(frozen=True)
class LessonDTO:
    """Lesson Data Transfer Object.

    Invariants:
    - [INV-ZAR-CENTS] monetary in 64-bit integer ZAR cents
    - [INV-PII-FERNET] PII via Fernet encryption + SHA-256 blind index
    - [INV-STDOUT-JSON] stdout JSON-only for CLIs
    """

    id: str
    title: str
    content: str
    partition: Partition
    zar_cents: int  # [INV-ZAR-CENTS] 64-bit integer ZAR cents
    pii_blob: bytes  # PII data, encrypted via Fernet
    ts: int = field(default_factory=lambda: int(__import__("time").time()))

    # Validation constants
    _MAX_ZAR_CENTS = 781000
    _VALID_PARTITIONS = (Partition.OSS, Partition.PROPRIETARY)

    def __post_init__(self) -> None:
        """Validate invariants after construction."""
        self._validate_id()
        self._validate_title()
        self._validate_content()
        self._validate_zar_cents()
        self._validate_partition()
        self._validate_pii_blob()

    def _validate_id(self) -> None:
        if not self.id or not self.id.strip():
            raise ValueError("Lesson id must not be empty")

    def _validate_title(self) -> None:
        if not self.title or not self.title.strip():
            raise ValueError("Lesson title must not be empty")

    def _validate_content(self) -> None:
        if not self.content:
            raise ValueError("Lesson content must not be empty")

    def _validate_zar_cents(self) -> None:
        if self.zar_cents < 0:
            raise ValueError("ZAR cents must be non-negative")
        if self.zar_cents > self._MAX_ZAR_CENTS:
            raise ValueError(f"ZAR cents must not exceed {self._MAX_ZAR_CENTS} (R7810/mo ceiling)")

    def _validate_partition(self) -> None:
        if self.partition not in self._VALID_PARTITIONS:
            raise ValueError("Partition must be oss or proprietary")

    def _validate_pii_blob(self) -> None:
        if not self.pii_blob:
            raise ValueError("PII blob must not be empty")

    def blind_index(self) -> str:
        """Compute SHA-256 blind index for searchable encryption.

        Enables full-text search without exposing PII content. The hash is computed
        over the encrypted pii_blob, so even the index reveals no plaintext information.
        """
        import hashlib

        return hashlib.sha256(self.pii_blob).hexdigest()


@dataclass(frozen=True)
class MCPEnvelope:
    """MCP (Message Crossing Protocol) envelope for stdio-based communication.

    Structure: {type, version, payload, session_id}
    All payloads are serialized as JSON to satisfy [INV-STDOUT-JSON].
    """

    type: str
    version: str = "2.0"
    payload: dict | None = None
    session_id: str | None = None

    def to_json(self) -> str:
        """Serialize to JSON string for stdio MCP transport."""
        import json

        return json.dumps(
            {
                "type": self.type,
                "version": self.version,
                "payload": self.payload or {},
                "session_id": self.session_id,
            }
        )

    @classmethod
    def from_json(cls, raw: str) -> MCPEnvelope:
        """Deserialize from JSON JSON-RPC 2.0 response."""
        import json

        data = json.loads(raw)
        return cls(
            type=data.get("type", ""),
            version=data.get("version", "2.0"),
            payload=data.get("payload"),
            session_id=data.get("session_id"),
        )


def make_lesson_submit_message(lesson: LessonDTO, session_id: str | None = None) -> MCPEnvelope:
    """Build a lesson-submit MCP message from a LessonDTO."""
    return MCPEnvelope(
        type="lesson-submit",
        payload={
            "id": lesson.id,
            "title": lesson.title,
            "content": lesson.content,
            "partition": lesson.partition.to_str(),
            "zar_cents": lesson.zar_cents,
            "pii_blob": lesson.pii_blob.hex(),  # hex-encode bytes for JSON serialization
            "blind_index": lesson.blind_index(),
            "ts": lesson.ts,
        },
        session_id=session_id,
    )


def parse_lesson_submit_message(raw: str) -> tuple[MCPEnvelope, LessonDTO]:
    """Parse a lesson-submit MCP message into envelope + LessonDTO.

    Returns (envelope, lesson_dto).
    """
    envelope = MCPEnvelope.from_json(raw)
    payload = envelope.payload or {}

    # Decode hex-encoded pii_blob back to bytes
    pii_blob_bytes = bytes.fromhex(payload.get("pii_blob", ""))

    partition = Partition.from_str(payload.get("partition", "oss"))

    lesson = LessonDTO(
        id=payload.get("id", ""),
        title=payload.get("title", ""),
        content=payload.get("content", ""),
        partition=partition,
        zar_cents=int(payload.get("zar_cents", "0")),
        pii_blob=pii_blob_bytes,
        ts=int(payload.get("ts", "0")),
    )

    return envelope, lesson


def parse_lesson_dto_from_dict(payload: dict) -> LessonDTO:
    """Parse a LessonDTO from a payload dict (e.g., from deserialized MCP envelope).

    Convenience function for when the payload is already a dict
    (as happens with stdio JSON-RPC 2.0 deserialization).
    """
    pii_blob_bytes = bytes.fromhex(payload.get("pii_blob", ""))

    partition = Partition.from_str(payload.get("partition", "oss"))

    return LessonDTO(
        id=payload.get("id", ""),
        title=payload.get("title", ""),
        content=payload.get("content", ""),
        partition=partition,
        zar_cents=int(payload.get("zar_cents", "0")),
        pii_blob=pii_blob_bytes,
        ts=int(payload.get("ts", "0")),
    )


# MCP message type constants
class MCPType:
    LESSON_SUBMIT = "lesson-submit"
    LESSON_SEARCH = "lesson-search"
    LESSON_RETRIEVE = "lesson-retrieve"
    PING = "ping"