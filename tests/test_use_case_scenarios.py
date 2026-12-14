"""Production use-case acceptance tests for pc_agent_memory_lite.

AC1: Store verified engineering lessons and recall top-ranked matches via SQLite FTS5 search.
AC2: Strict OSS vs proprietary partition isolation (OSS query never leaks proprietary memories).
AC3: Session receipt deduplication / supersession across repeated writes.
AC4: Persistence across reopen and WAL safety under multi-entry batch operations.
AC5: Pure JSON stdout CLI/MCP contract ([INV-STDOUT-JSON]) and invalid query fail-closed handling.

Only real exported classes and functions from src/ are used.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile

from pc_agent_memory_lite.adapters import (
    MinimalFernetCryptoAdapter,
    PartitionGateAdapter,
    SqliteFTS5Adapter,
)
from pc_agent_memory_lite.cli import (
    LessonSubmitImpl,
    handle_lesson_search,
    main,
)
from pc_agent_memory_lite.domain import (
    LessonDTO,
    MCPEnvelope,
    Partition,
    make_lesson_submit_message,
)


def _cleanup_db(db_path: str) -> None:
    """Remove a SQLite database and its WAL sidecar files."""
    for suffix in ("", "-wal", "-shm"):
        path = db_path + suffix
        if os.path.exists(path):
            os.unlink(path)


def _make_lesson(lesson_id: str, title: str, content: str, partition: Partition, zar_cents: int, pii: bytes) -> LessonDTO:
    """Build a LessonDTO for use-case tests."""
    return LessonDTO(
        id=lesson_id,
        title=title,
        content=content,
        partition=partition,
        zar_cents=zar_cents,
        pii_blob=pii,
    )


def test_ac1_store_and_recall_top_ranked_fts5():
    """AC1: Store verified engineering lessons; recall top-ranked matches via SQLite FTS5 search."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name
    try:
        crypto = MinimalFernetCryptoAdapter()
        fts = SqliteFTS5Adapter(db_path=db_path)
        gate = PartitionGateAdapter()
        submit = LessonSubmitImpl(crypto, fts, gate)

        lessons = [
            _make_lesson(
                "ac1-lesson-a",
                "Memory leak detection in C++",
                (
                    "Memory leak detection in C++ requires careful memory management. "
                    "Memory tools such as valgrind help find memory leaks in long running services."
                ),
                Partition.OSS,
                250,
                b"engineer: alice@example.com",
            ),
            _make_lesson(
                "ac1-lesson-b",
                "Brief memory note",
                "A single mention of memory in a cache context.",
                Partition.OSS,
                100,
                b"engineer: bob@example.com",
            ),
            _make_lesson(
                "ac1-lesson-c",
                "Redis caching strategy",
                "Use Redis with TTL eviction for hot key caching strategies.",
                Partition.OSS,
                300,
                b"engineer: carol@example.com",
            ),
        ]

        # Store verified engineering lessons through the submit path
        for lesson in lessons:
            assert submit.submit_lesson(lesson) is True

        # Recall top-ranked matches for "memory"
        results = fts.search("memory")
        ids = [lesson.id for lesson, _ in results]

        # Irrelevant lesson must not be returned
        assert "ac1-lesson-c" not in ids
        assert len(ids) >= 2

        # Lesson-a has the most term occurrences, so it must rank top
        assert ids[0] == "ac1-lesson-a"

        # Ranks must be ascending (best match first via ORDER BY rank)
        ranks = [rank for _, rank in results]
        assert all(ranks[i] <= ranks[i + 1] for i in range(len(ranks) - 1))

        top_lesson, _top_rank = results[0]
        assert top_lesson.id == "ac1-lesson-a"
        assert "valgrind" in top_lesson.content

        fts.close()
    finally:
        _cleanup_db(db_path)


def test_ac2_oss_query_never_leaks_proprietary_memories():
    """AC2: Strict OSS vs proprietary partition isolation."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name
    try:
        crypto = MinimalFernetCryptoAdapter()
        fts = SqliteFTS5Adapter(db_path=db_path)
        gate = PartitionGateAdapter()
        submit = LessonSubmitImpl(crypto, fts, gate)

        oss_lesson = _make_lesson(
            "ac2-oss-1",
            "Gradient descent optimization",
            "Gradient descent optimization for engineering teams.",
            Partition.OSS,
            150,
            b"oss contact: oss@example.com",
        )
        prop_lesson = _make_lesson(
            "ac2-prop-1",
            "Proprietary gradient descent tuning",
            "Gradient descent optimization for engineering trade secrets.",
            Partition.PROPRIETARY,
            900,
            b"prop contact: prop@example.com",
        )

        # OSS writer can store OSS lessons
        assert submit.submit_lesson(oss_lesson) is True
        # OSS writer is fail-closed on proprietary writes
        assert submit.submit_lesson(prop_lesson) is False
        # Store the proprietary lesson directly at the adapter layer for read-gating tests
        fts.store(prop_lesson)

        # OSS-scoped query must never return proprietary rows
        oss_results = fts.search("engineering", partition=Partition.OSS)
        oss_ids = [lesson.id for lesson, _ in oss_results]
        assert "ac2-oss-1" in oss_ids
        assert "ac2-prop-1" not in oss_ids

        # Proprietary-scoped query returns only proprietary rows
        prop_results = fts.search("engineering", partition=Partition.PROPRIETARY)
        prop_ids = [lesson.id for lesson, _ in prop_results]
        assert "ac2-prop-1" in prop_ids
        assert "ac2-oss-1" not in prop_ids

        # Gate enforcement at the boundary
        assert gate.can_read(Partition.PROPRIETARY, viewer_partition=Partition.OSS) is False
        assert gate.can_write(Partition.PROPRIETARY, writer_partition=Partition.OSS) is False
        assert gate.can_read(Partition.OSS, viewer_partition=Partition.OSS) is True

        # MCP handler path: OSS partition filter leaks nothing proprietary
        env = MCPEnvelope(type="lesson-search", payload={"term": "engineering", "partition": "oss"})
        response = handle_lesson_search(env, fts, gate)
        assert response is not None
        assert response.type == "lesson-search-response"
        handler_ids = [item["id"] for item in (response.payload or {}).get("results", [])]
        assert "ac2-prop-1" not in handler_ids

        fts.close()
    finally:
        _cleanup_db(db_path)


def test_ac3_session_receipt_deduplication_and_supersession():
    """AC3: Repeated writes of the same session receipt id deduplicate; latest write supersedes."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name
    try:
        crypto = MinimalFernetCryptoAdapter()
        fts = SqliteFTS5Adapter(db_path=db_path)
        gate = PartitionGateAdapter()
        submit = LessonSubmitImpl(crypto, fts, gate)

        receipt_id = "ac3-sess-receipt-1"
        assert submit.submit_lesson(
            _make_lesson(receipt_id, "Session receipt v1", "initial session receipt content", Partition.OSS, 100, b"receipt pii v1")
        ) is True
        assert submit.submit_lesson(
            _make_lesson(receipt_id, "Session receipt v2", "superseded session receipt content v2", Partition.OSS, 200, b"receipt pii v2")
        ) is True
        assert submit.submit_lesson(
            _make_lesson(receipt_id, "Session receipt v3", "final superseded session receipt content v3", Partition.OSS, 300, b"receipt pii v3")
        ) is True

        fts.close()

        # Reopen and confirm deduplication: exactly one row per session receipt id
        fts2 = SqliteFTS5Adapter(db_path=db_path)
        try:
            results = fts2.search("receipt")
            ids = [lesson.id for lesson, _ in results]
            assert len(results) == 1
            assert ids == [receipt_id]
            # Latest write wins (supersession)
            found, _rank = results[0]
            assert found.content == "final superseded session receipt content v3"
            assert found.zar_cents == 300
            assert "initial" not in found.content
            assert "v2" not in found.title
        finally:
            fts2.close()
    finally:
        _cleanup_db(db_path)


def test_ac4_persistence_across_reopen_and_wal_batch_safety():
    """AC4: Data persists across reopen; WAL journal mode is safe under multi-entry batch writes."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name
    try:
        fts = SqliteFTS5Adapter(db_path=db_path)

        # Multi-entry batch write
        batch = [
            _make_lesson(
                f"ac4-batch-{i}",
                f"Batch lesson {i}",
                f"Distributed systems batchunique{i} persistence verification.",
                Partition.OSS,
                50 * (i + 1),
                f"batch-pii-{i}".encode(),
            )
            for i in range(6)
        ]
        for lesson in batch:
            fts.store(lesson)

        # WAL safety: journal_mode=WAL active and wal sidecar present during batch operations
        check_con = sqlite3.connect(db_path)
        try:
            assert check_con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        finally:
            check_con.close()
        assert os.path.exists(db_path + "-wal")

        fts.close()

        # Persistence across reopen: every batch entry is still retrievable
        fts2 = SqliteFTS5Adapter(db_path=db_path)
        try:
            for lesson in batch:
                term = f"batchunique{lesson.id.split('-')[-1]}"
                results = fts2.search(term)
                ids = [found.id for found, _ in results]
                assert lesson.id in ids
                found, _rank = results[0]
                assert found.content == lesson.content
                assert found.zar_cents == lesson.zar_cents
        finally:
            fts2.close()
    finally:
        _cleanup_db(db_path)


def test_ac5_pure_json_stdout_contract_and_fail_closed_invalid_query():
    """AC5: CLI/MCP stdout is strict JSON ([INV-STDOUT-JSON]); invalid queries fail closed."""
    default_db = "/tmp/pc_agent_memory_lite.db"
    _cleanup_db(default_db)
    try:
        oss_lesson = _make_lesson(
            "ac5-oss-1",
            "Observability tracing lesson",
            "Distributed tracing with OpenTelemetry for observability.",
            Partition.OSS,
            125,
            b"ac5 agent pii",
        )
        prop_lesson = _make_lesson(
            "ac5-prop-1",
            "Proprietary tracing",
            "Proprietary tracing internals.",
            Partition.PROPRIETARY,
            500,
            b"ac5 proprietary pii",
        )

        submit_env = make_lesson_submit_message(oss_lesson)
        submit_prop_env = make_lesson_submit_message(prop_lesson)  # OSS writer: must fail closed
        search_env = MCPEnvelope(type="lesson-search", payload={"term": "tracing"})
        invalid_env = MCPEnvelope(
            type="lesson-search", payload={"term": "tracing", "partition": "invalid"}
        )
        ping_env = MCPEnvelope(type="ping")
        shutdown_env = MCPEnvelope(type="shutdown")

        stdin_input = "".join(env.to_json() + "\n" for env in [submit_env, search_env, invalid_env, submit_prop_env, ping_env, shutdown_env])

        old_stdin, old_stdout = sys.stdin, sys.stdout
        sys.stdin = io.StringIO(stdin_input)
        sys.stdout = io.StringIO()
        try:
            main()
            output = sys.stdout.getvalue()
        finally:
            sys.stdin, sys.stdout = old_stdin, old_stdout

        lines = [line for line in output.splitlines() if line.strip()]

        # [INV-STDOUT-JSON]: every stdout line must be strict JSON
        envelopes = [json.loads(line) for line in lines]

        types = [envelope.get("type") for envelope in envelopes]
        assert "system" in types  # startup notification is JSON too
        assert "lesson-submit-response" in types
        assert "lesson-search-response" in types
        assert "error" in types  # invalid query produces an error envelope, still JSON
        assert "pong" in types

        # Valid OSS submit succeeded
        success_submits = [
            envelope
            for envelope in envelopes
            if envelope.get("type") == "lesson-submit-response"
            and envelope.get("payload", {}).get("success") is True
        ]
        assert len(success_submits) >= 1

        # Search returned the stored lesson
        search_responses = [
            envelope for envelope in envelopes if envelope.get("type") == "lesson-search-response"
        ]
        assert len(search_responses) >= 1
        search_ids = [
            item["id"]
            for envelope in search_responses
            for item in (envelope.get("payload") or {}).get("results", [])
        ]
        assert "ac5-oss-1" in search_ids

        # Invalid query fails closed: error envelope code -32603, nothing leaked
        error_envelopes = [envelope for envelope in envelopes if envelope.get("type") == "error"]
        assert any((envelope.get("payload") or {}).get("code") == -32603 for envelope in error_envelopes)
        assert "ac5-prop-1" not in search_ids

        # Proprietary submit from an OSS writer fails closed (still JSON, success False)
        failed_submits = [
            envelope
            for envelope in envelopes
            if envelope.get("type") == "lesson-submit-response"
            and envelope.get("payload", {}).get("success") is False
        ]
        assert len(failed_submits) >= 1

        # main() returned cleanly after shutdown (no unhandled exception)
    finally:
        _cleanup_db(default_db)
