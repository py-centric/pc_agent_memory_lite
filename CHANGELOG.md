# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-10

### Fixed
- Resolved all type checker (ty) errors across source and test files:
  - Fixed test mocks to properly implement port protocols (SqliteFTS5Port, FernetCryptoPort)
  - Fixed `response.payload` None handling in test assertions
  - Fixed `readline` method signature in test mock
  - Fixed invalid Partition enum usage in test
- Fixed complexity violations (ruff C901, radon, xenon):
  - Split `main()` in cli.py (was C/13) into `_create_error_envelope`, `_dispatch_message`, `_initialize_adapters`, `_initialize_handlers`, `_send_startup_notification`, `_process_envelope`
  - Split `LessonDTO.__post_init__` in domain.py (was B/10) into `_validate_id`, `_validate_title`, `_validate_content`, `_validate_zar_cents`, `_validate_partition`, `_validate_pii_blob`
- Fixed bandit security issue:
  - Replaced hardcoded `/tmp/pc_agent_memory_lite.db` with `tempfile.gettempdir()` via `_default_db_path()` function

### Changed
- Bumped version to 1.0.0 for GA release
- Extracted validation constants in LessonDTO

### Compliance
- Zero ruff C901 complexity violations
- Zero radon cyclomatic complexity violations (max B/8)
- Zero xenon complexity violations
- Zero ty type errors
- Zero bandit security issues
- Zero gitleaks secrets
- Zero Unicode em-dash/en-dash violations