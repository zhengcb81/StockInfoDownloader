# P5-09 — seven-dimension real offline E2E evidence

Frozen baseline: `origin/v2-clean-rewrite` @ `2b49e537399aebf68183f647b7ef948ebb0efcd1`.
Branch: `codex/p5-09-sid-e2e-20261208` (isolated worktree, `core.autocrlf=false`).

All dimensions run the shipped CLI as its own OS process against a real
`ThreadingHTTPServer` bound to `127.0.0.1:0`. The only seam is the child's
`sitecustomize` (`tests/fixtures/p5_offline/`), which maps the two official
CNINFO hosts onto that loopback server and refuses every other destination
before provider code loads. Nothing is patched in-process and nothing is
`runpy`-ed: configuration loading, request building, identity resolution, the
pagination engine, the streamed PDF transport, atomic publication, budget
accounting and the JSON protocol are production code.

## Dimension map

| # | File | Cases | Landed |
|---|------|-------|--------|
| D1 | `tests/e2e/test_p5_d1_main_chain.py` | 10 | Official candidate + exact request form (`column=sse`, `stock=<code>,<org>`, `seDate=2024-01-01~2025-12-31`, `category_ndbg_szsh`); identity query charged to the same budget; streamed PDF with measured SHA-256/length, `%PDF-` magic, `200` status, no `.part` residue; single sorted JSON line; multi-year `latest_as_of` window; over-budget refusal with clean staging; **reuse**: a repeat run issues zero PDF transfers and leaves the stored original byte-identical, and the ordinary batch entry skips a completed company from its progress ledger with a paired negative control proving the skip is real |
| D2 | `tests/e2e/test_p5_d2_startup_failfast.py` | 24 | Missing/unparseable/invalid config (6 field-level cases), unparseable/empty payload, invalid request parameters (5 cases), missing `--staging-dir`, unusable staging path, unusable state-root environment — every one refused with **zero** HTTP requests, and the real `Path.home()` gaining no entry. Plus: the refusal is recorded through a **real rollover** (a sink pre-filled past its 10 MiB budget archives into `.1` and the refusal lands in the fresh active file); a poisoned state root is proven diagnostics-only (a valid run still succeeds, the poisoned root is never created, and the configured sink records the run); a hostile security code is proven to be *data* (verbatim form value at the one official endpoint, never a path/host, honest `confirmed_empty`); and traversal-shaped candidate metadata is neutralised into a single filename that stays inside staging |
| D3 | `tests/e2e/test_p5_d3_kill_cold_recovery.py` | 3 | Real `TerminateProcess`/`SIGKILL` mid-body: no PDF impostor (only a hidden `.sid-*.part`), zero surviving descendants (console host excluded and documented), fsynced JSONL still valid; cold recovery re-fetches only the interrupted document while the finished one is never requested again and stays byte-identical; a repeat run duplicates nothing |
| D4 | `tests/e2e/test_p5_d4_upstream_faults.py` | 10 | `Content-Length: 10000` with a 500-byte `%PDF-` prefix then disconnect, 200 headers then drop, HTML challenge body, non-PDF body (`pdf_magic_invalid`, non-retryable), HTTP 500, malformed announcement JSON, missing `totalRecordNum`; corrupted read-only org-id cache degrades to the official query; torn JSONL tail preserved verbatim with the next record landing; corrupted progress ledger starts fresh instead of reusing a ghost. Every document failure leaves an existing original untouched |
| D5 | `tests/e2e/test_p5_d5_log_disk_faults.py` | 5 | Configured sink + primary + fallback diagnostic dirs all physically unusable: business exit code and stdout identical to the healthy control, one accurate stderr warning, no `.tmp` residue; read-only primary falls back to the writable channel; **all 32 adversarial credential vectors** plus 4 benign controls pass through the shipped redactor in its own process (0 leaks, 0 over-redaction); the full corpus also travels end-to-end through a refused CLI launch and leaks into nothing; a log failure never masks the real upstream failure |
| D6 | `tests/e2e/test_p5_d6_windows_native.py` | 8 | `new_visible_windows == 0` over the live descendant tree; a **~205-character** staging path containing `#`/`%` round-trips the document (kept inside the classic path limit); two real OS processes race the production durable sink's rollover (300/300 records, 0 corrupt lines, 0 orphans, archives produced); a directory in place of the log file is refused without losing the answer or writing through it; that refusal is proven at the **OS layer** from the production sink constructor (`PermissionError`/errno 13 on Windows, `IsADirectoryError`/errno 21 on POSIX); a symlinked directory target can never become a sink (refused when the platform grants symlink creation, WinError 1314 asserted when it does not — no skip); an atomic publish under a real Windows sharing hold is retried and succeeds with the destination never absent, and a hold that never lifts is refused with the native `WinError 5/32/33` cause and the original intact |
| D7 | `tests/e2e/test_p5_d7_clean_wheel_install.py` | 4 | Offline wheel (`pip wheel --no-build-isolation --no-index --no-deps`) into a fresh venv, every one of the three `[project.scripts]` launched from an **empty** directory with `PYTHONPATH=""`, distribution resolving inside the venv's site-packages (never the worktree), and the full discover→fetch chain with SHA verification through the installed console entry |

64 cases. Locally (Windows, Python 3.13) the seven files take ~136 s; the whole
offline suite is green.

## Findings (honest)

1. **The 32-vector redaction corpus had a real escaped-carrier gap.** Through
   the CLI, an attacker value is echoed with `%r`, which adds an escaping layer;
   `redact()` folded physical newlines and singly escaped ones but not an escaped
   tab (`Bearer\n\t<token>`) nor a second escaping layer. Two vectors (`V12`,
   `V32`) leaked in that carrier. The fix is three constants in
   `src/stockinfo_dl/observability/redaction.py` (`_ESCAPED_FOLD` replaces the
   escaped branch of `_FOLD`, `_FOLDED_CONTINUATIONS` and `_FOLD_AFTER_WS`). It
   keeps 32/32 vectors redacted at the raw, once-escaped and twice-escaped
   carriers, keeps 4/4 benign controls intact, stays idempotent, and leaves the
   linear-time guarantee green. This is a production change in a test card, made
   because D5's "32 classes, zero leak" gate is not satisfiable otherwise.
2. **The provider CLI has no staged-file skip.** A repeated `fetch` re-downloads
   by design. "Second run, 0 new downloads" is therefore asserted on the two
   surfaces that really express it: the discovery/ingest boundary (zero PDF
   transfers, immutable original) and the ordinary batch entry's progress
   ledger (a completed company is not dispatched at all). Claiming a repeated
   fetch is free of transfers would have been false.
3. **No environment variable is a startup gate.** The state root and diagnostic
   dirs are read lazily and treated as diagnostics-only; an unusable state root
   cannot reach the network, cannot break a valid run, and never falls back to
   writing in the user profile. D2 asserts that real contract instead of
   inventing a gate.
4. **There is no stock-code format gate either.** A hostile code is *data*: it
   is carried verbatim as a form value to the single official endpoint and the
   upstream decides. D2 asserts the property that actually protects the caller —
   the value never becomes a path segment or a host — and that the resulting
   empty read is still reported honestly (`confirmed_empty`). Traversal-shaped
   provider metadata is separately proven to be neutralised into one filename
   that stays inside staging.
5. **POSIX has no sharing violation.** The "hold that never lifts" case asserts a
   refusal on Windows (with the native `WinError 5/32/33` cause in the message)
   and an atomic publish on POSIX, from the same code path.
6. **A directory is the deterministic blocker; symlink creation is privileged.**
   The OS-level refusal is asserted from the production sink constructor
   (`PermissionError`/errno 13 on Windows, `IsADirectoryError`/errno 21 on
   POSIX). Symlink-to-directory is covered by an OS-capability branch: refused
   and never written through when the privilege exists, WinError 1314 asserted
   when it does not — the case never skips.
7. **`conhost.exe` is not a spawned child.** A `CREATE_NO_WINDOW` console child
   still gets an OS console host; the descendant helper excludes it explicitly
   so "zero surviving descendants" is a true statement about tool processes.
8. **D7's venv inherits the declared runtime dependency.** The wheel and its
   distribution are installed into the venv and resolve there (proven), but the
   venv is created with `--system-site-packages` so the single declared
   dependency (`requests`) is importable without a package index; a truly empty
   site tree would need a network install. The isolation claim is therefore
   scoped precisely: the *distribution* comes only from the wheel.

## Gate evidence (local, this change)

| Gate | Result |
|------|--------|
| `verify-manifest --expected-version 2.0.0` | `valid: true`, `errors: []` |
| `baseline-diff --old <2b49e53 baseline> --new <current>` | `valid: true`, `errors: []`, cycles 0/0/0 |
| `ci-contract --root . --config ci_contract.json` | `valid: true`, `errors: []` |
| `scan --strict --no-slack --zero-rule AT-11/13/14` (exact CI argv) | `rc == 0`, `zero_rule_violations: []`, no slack, no unregistered/stale sources, 0 cycles |
| `ruff check --no-cache src main.py tests tools` | All checks passed |
| `compileall -q src` | 0 errors |
| `mypy --platform win32` / `--platform linux` (py3.10) | `Success: no issues found in 62 source files` (both) |
| `pytest -m "not live"` (whole suite) | green |
| New `# type: ignore` / CRLF | 0 / 0 |
| `tools/anti_trick_gate_spec/` (v2.0.0) | unmodified; consumed read-only by D5/D6 |

`requirements-test.txt` gained `setuptools>=64` and `wheel>=0.42` so the wheel
build in D7 is deterministic and fully offline (`--no-build-isolation
--no-index`); CI already installs this file.
