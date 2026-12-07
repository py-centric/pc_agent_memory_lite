# pc_agent_memory_lite

**Zero-dep Python 3.12+ stdlib agent memory system** with embedded SQLite FTS5 for verified engineering lesson persistence and session receipt sharing across Antigravity, opencode, pi, and kiro-cli.

## Overview

pc_agent_memory_lite is a single-binary, offline-first agent memory system that enforces strict OSS/Proprietary partition isolation with Fernet PII encryption and SHA-256 blind indexing. All components use Python 3.12+ stdlib only - zero third-party runtime dependencies.

## Key Invariants

- **[INV-ZAR-CENTS]** Monetary amounts as 64-bit integer ZAR cents (range: 0..781000)
- **[INV-PII-FERNET]** PII encrypted via minimal Fernet (AES-128-CBC PKCS#1 v1.5 scheme) with SHA-256 blind index
- **[INV-STDOUT-JSON]** Strict JSON-only stdout for all CLIs
- **[INV-PARTITION-GATE]** Cross-partition reads/writes blocked per OSS/proprietary tagging
- **Zero Unicode em-dashes (U+2014) or en-dashes (U+2013)** in any file

## Tech Stack

| Layer | Technology |
|---|---|
| **Language** | Python 3.12+ stdlib only |
| **Database** | Embedded SQLite 3.45+ with FTS5 extension (public domain) |
| **MCP** | stdio-based JSON-RPC 2.0 message crossing protocol |
| **Encryption** | Minimal Fernet (stdlib: hashlib, hmac, os) + SHA-256 blind index |
| **Full-Text Search** | SQLite FTS5 virtual index |
| **Build** | `uv sync --all-extras --dev && uv run ruff check . && uv run pytest` |

## Architecture

Clean Hexagonal Architecture with driver/driven ports and adapters:

### Driver Ports (initiated by caller)
- **stdio-mcp**: Standard input/output JSON-RPC 2.0 message crossing protocol
- **lesson-submit**: Submit verified engineering lessons for persistence

### Driven Ports (consumed by engine)
- **sqlite-fts5**: Embedded full-text search adapter
- **fernet-crypto**: Fernet encryption service for PII protection
- **partition-gate**: OSS/proprietary partition enforcement boundary

### Adapters
- `SqliteFTS5Adapter` - SQLite FTS5 storage with ACID transactions
- `MinimalFernetCryptoAdapter` - stdlib-only Fernet-compatible encryption
- `PartitionGateAdapter` - OSS/proprietary cross-partition enforcement

## Sequence flows

### Submit lesson

1. Agent sends stdio MCP `lesson-submit` message with lesson DTO payload
2. Memory engine checks partition tagging and ZAR cents range
3. PII blob encrypted via minimal Fernet + SHA-256 blind index generated
4. Lesson stored in SQLite FTS5 with full-text search index rebuilt
5. Response returned via stdio MCP

### Search lessons

1. Query agent sends stdio MCP `lesson-search` with search term
2. Engine queries SQLite FTS5 with partition gating
3. Results ranked by FTS5 relevance, returned via stdio MCP JSON-RPC 2.0

## Installation

```bash
uv sync --all-extras --dev
```

Run checks:

```bash
uv run ruff check .
uv run pytest --cov=src --cov-branch --cov-report=term-missing --cov-fail-under=90
```

## CLI Usage

The binary provides a stdio-based JSON-RPC 2.0 MCP server. Connect via process substitution:

```bash
# Example: running the pc_agent_memory_lite CLI
python -m pc_agent_memory_lite

# Or via stdio process substitution:
./pc_agent_memory_lite < <(echo '{"type": "lesson-submit", "payload": {...}}')
```

## License

MIT. See `LICENSE` for full text.

## Declared Out of Scope

- Docker container orchestration
- Kubernetes cluster deployment
- Multi-tenant SaaS hosting
- Real-time WebSocket streaming
- External database server management
