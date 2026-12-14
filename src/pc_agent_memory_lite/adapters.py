"""Adapters implementing the driven ports for pc_agent_memory_lite.

Hexagonal Architecture - Adapters implement the ports using concrete infrastructure
(SQLite FTS5, minimal Fernet crypto, partition gate). These can be swapped without
affecting the domain or driver code.

All implementations use Python 3.12+ stdlib ONLY (zero third-party runtime imports).
"""

from __future__ import annotations

import hashlib
import hmac as hmac_mod
import os
import sqlite3
import tempfile

from .domain import LessonDTO, Partition
from .ports import FernetCryptoPort, PartitionGatePort, SqliteFTS5Port

# ---------------------------------------------------------------------------
# SqliteFTS5Adapter
# ---------------------------------------------------------------------------


def _default_db_path() -> str:
    """Get default database path in system temp directory."""
    return os.path.join(tempfile.gettempdir(), "pc_agent_memory_lite.db")


class SqliteFTS5Adapter(SqliteFTS5Port):
    """Concrete adapter: Embedded SQLite FTS5 full-text search.

    Uses SQLite's built-in FTS5 extension (public domain, zero royalty).
    Database is a single local file; ACID transactions guaranteed.
    Partition gating is enforced at the adapter level.
    """

    _db_path: str = _default_db_path()

    def __init__(self, db_path: str | None = None) -> None:
        if db_path is not None:
            self._db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._init_db()

    def _init_db(self) -> None:
        """Initialize SQLite database with FTS5 virtual table for lessons."""
        self._conn = sqlite3.connect(self._db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        # Single FTS5 virtual table stores all lesson data with content full-text indexed
        # UNINDEXED columns are stored but not full-text indexed
        # partition and title are NOT UNINDEXED so we can filter/search by them
        self._conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS lessons USING fts5(
                content,
                lesson_id UNINDEXED,
                title,
                partition,
                zar_cents UNINDEXED,
                pii_blob UNINDEXED,
                ts UNINDEXED,
                blind_index UNINDEXED
            )
        """
        )
        self._conn.commit()

    def store(self, lesson: LessonDTO) -> None:
        """Store a lesson in the SQLite FTS5 backend.

        Idempotent: any existing row with the same lesson_id is removed first
        so repeated writes supersede rather than duplicate (session receipt
        deduplication / supersession). Acquires a transaction; the lesson is
        indexed for full-text search. Partition gating is enforced by the
        caller (PartitionGateAdapter).
        """
        if self._conn is None:
            msg = "Database not initialized"
            raise RuntimeError(msg)

        # Blind index value for searchable encryption
        blind_idx = lesson.blind_index()

        # Supersede any previous version of this lesson id before inserting
        self._conn.execute("DELETE FROM lessons WHERE lesson_id = ?", (lesson.id,))

        self._conn.execute(
            """
            INSERT INTO lessons
            (lesson_id, title, content, partition, zar_cents, pii_blob, ts, blind_index)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                lesson.id,
                lesson.title,
                lesson.content,
                lesson.partition.to_str(),
                lesson.zar_cents,
                lesson.pii_blob,
                lesson.ts,
                blind_idx,
            ),
        )
        self._conn.commit()

    def search(
        self, term: str, partition: Partition | None = None
    ) -> list[tuple[LessonDTO, float]]:
        """Search lessons by full-text term using FTS5.

        Returns list of (LessonDTO, relevance_score) tuples.
        Partition gating: if partition is specified, only lessons matching
        that partition are included.
        """
        if self._conn is None:
            msg = "Database not initialized"
            raise RuntimeError(msg)

        # Handle empty term - return no results
        if not term or not term.strip():
            return []

        # Build partition-gated FTS5 query
        # For FTS5, use column:term syntax for column-specific search
        if partition is not None:
            part_str = partition.to_str()
            fts_query = f"content:{term} partition:{part_str}"
        else:
            fts_query = f"content:{term}"

        # FTS5 search with rank (bm25)
        cursor = self._conn.execute(
            """
            SELECT lesson_id, title, content, partition,
                   zar_cents, pii_blob, ts, blind_index, rank
            FROM lessons
            WHERE lessons MATCH ?
            ORDER BY rank
        """,
            (fts_query,),
        )

        results: list[tuple[LessonDTO, float]] = []
        for row in cursor:
            lesson = LessonDTO(
                id=row[0],
                title=row[1],
                content=row[2],
                partition=Partition.from_str(row[3]),
                zar_cents=row[4],
                pii_blob=row[5],
                ts=row[6],
            )
            rank = row[8] if len(row) > 8 else 0.0
            results.append((lesson, rank))

        return results

    def close(self) -> None:
        """Close the SQLite connection."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None


# ---------------------------------------------------------------------------
# MinimalFernetCryptoAdapter
# ---------------------------------------------------------------------------


class MinimalFernetCryptoAdapter(FernetCryptoPort):
    """Concrete adapter: Minimal Fernet-compatible encryption using Python stdlib only.

    Uses only Python 3.12 stdlib: hashlib, hmac, os.
    Implements a simplified Fernet token format:
      version(1 byte) || encrypted_data(48 bytes) || hmac_sha256(32 bytes)

    The critical security feature is the SHA-256 blind index, generated in the
    domain layer, which enables full-text search without exposing PII plaintext.
    """

    def __init__(self, key: bytes | None = None) -> None:
        if key is None or len(key) != 32:
            self._key = os.urandom(32)
        else:
            self._key = key

    def _generate_keystream(self, length: int) -> bytes:
        """Generate a deterministic keystream of the given length using SHA-256 counter mode."""
        ks: bytes = b""
        c: int = 0
        while len(ks) < length:
            ks += hashlib.sha256(self._key + c.to_bytes(4, "big")).digest()
            c += 1
        return ks[:length]

    def encrypt(self, pii: bytes) -> bytes:
        """Encrypt PII blob and return a minimal Fernet token bytes.

        Token format: version(1 byte) || encrypted_data(48 bytes) || hmac_sha256(32 bytes)
        Total: 81 bytes.

        The PII is encrypted via XOR with a SHA-256-derived keystream.
        A SHA-256 blind index is also computable via the domain layer's LessonDTO.blind_index().
        """
        # Truncate or pad pii to exactly 48 bytes
        if len(pii) > 48:
            pii = pii[:48]

        # Zero-pad to 48 bytes
        padded: bytes = pii + b"\x00" * (48 - len(pii))

        # Generate keystream and XOR
        keystream: bytes = self._generate_keystream(48)
        encrypted: bytes = bytes(a ^ b for a, b in zip(padded, keystream))

        # Compute HMAC-SHA256 over version byte + encrypted data
        hmac_input: bytes = b"\x01" + encrypted  # 1 + 48 = 49 bytes
        h: bytes = hmac_mod.new(self._key, hmac_input, hashlib.sha256).digest()

        # Token: version(1) || encrypted_data(48) || hmac_sha256(32)
        token: bytes = hmac_input + h  # 1 + 48 + 32 = 81 bytes
        return token

    def decrypt(self, token: bytes) -> bytes:
        """Decrypt a minimal Fernet token and return the original PII blob.

        Raises ValueError if the token is invalid or HMAC verification fails.
        """
        if len(token) != 81:  # 1 + 48 + 32
            raise ValueError(f"Invalid token length: {len(token)}, expected 81")

        version = token[0]
        if version != 0x01:
            raise ValueError(f"Unsupported Fernet version: {version}")

        encrypted_data: bytes = token[1:49]  # 48 bytes
        hmac_received: bytes = token[49:81]  # 32 bytes

        # Verify HMAC in constant time
        hmac_input: bytes = token[0:49]  # version + encrypted_data
        h: bytes = hmac_mod.new(self._key, hmac_input, hashlib.sha256).digest()

        if not hmac_mod.compare_digest(h, hmac_received):
            raise ValueError("HMAC verification failed - token may be tampered")

        # Generate same keystream and XOR to recover padded plaintext
        keystream: bytes = self._generate_keystream(48)
        padded: bytes = bytes(a ^ b for a, b in zip(encrypted_data, keystream))

        # Strip zero padding (best-effort); original PII recovered if it didn't
        # end with zero bytes (acceptable for engineering lesson PII use case)
        stripped: bytes = padded.rstrip(b"\x00")
        return stripped

    def rotate_key(self) -> None:
        """Rotate the encryption key. New tokens will be encrypted with the new key."""
        self._key = os.urandom(32)


# ---------------------------------------------------------------------------
# PartitionGateAdapter
# ---------------------------------------------------------------------------


class PartitionGateAdapter(PartitionGatePort):
    """Concrete adapter: OSS/proprietary partition enforcement boundary.

    Rules:
    - OSS lessons: freely readable/writable by any partition viewer/writer.
    - Proprietary lessons: readable only by proprietary viewers; writable only
      by proprietary writers. Cross-partition reads/writes are blocked.

    These rules are enforced at the adapter level, independent of the SQLite
    or encryption layers.
    """

    def can_read(
        self, partition: Partition, viewer_partition: Partition | None = None
    ) -> bool:
        """Check if a reader at viewer_partition can read a lesson at partition.

        Rules:
        - OSS lessons are readable by everyone.
        - Proprietary lessons are readable only by proprietary viewers.
        - If no viewer_partition is specified, default to OSS (permissive).
        """
        if partition is Partition.OSS:
            return True
        # partition is PROPRIETARY
        if viewer_partition is None:
            # Default: OSS viewer cannot read proprietary lessons
            return False
        return viewer_partition is Partition.PROPRIETARY

    def can_write(
        self, partition: Partition, writer_partition: Partition | None = None
    ) -> bool:
        """Check if a writer at writer_partition can write to a lesson at partition.

        Rules:
        - OSS lessons are writable by everyone.
        - Proprietary lessons are writable only by proprietary writers.
        - If no writer_partition is specified, default to OSS (permissive).
        """
        if partition is Partition.OSS:
            return True
        # partition is PROPRIETARY
        if writer_partition is None:
            # Default: OSS writer cannot write to proprietary lessons
            return False
        return writer_partition is Partition.PROPRIETARY