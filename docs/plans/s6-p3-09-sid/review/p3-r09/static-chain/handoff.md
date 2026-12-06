# P3-R09 · StockInfoDLSimple 第二梯队治本切片交接（静态链 / 双平台聚合 / 脱敏与轮转）

> 施工卡：company-wiki `docs/plans/ecosystem-quality-audit-2026-11-27/harness_lanes/p3-r09-sid-remediation.md` · 规范：同一目录下 `p3-remediation-spec.md` · 总控规则：同一目录下 `priority-and-dispatch-20261202.md`
>
> 本文件记录本卡「除 `SID-G07` 之外」的剩余切片（`SID-G07` 见同目录 [`sid-g07/handoff.md`](../sid-g07/handoff.md)）。四件套（`handoff.json` / `runtime_gate_evidence.json` / `review_receipt.json`）留给整仓 `G1–G8` 终审脚本自动汇总，此处不手写。

## 一、范围与基线

| 项 | 值 |
| --- | --- |
| 工区 / 分支 | `C:/Temp/s6a/p3r-sid` · `codex/p3-r09-sid-20261205` |
| 基线 | `v2-clean-rewrite@d1322c8` |
| 冻结候选 | `736faa828474b3e8dc24d3fcb55bb7ece2d875b2`（首版）→ 见 PR 最终 head |
| 规范版本 | `anti_trick_gate_spec` **2.0.0**（`company-wiki` master `4da34cdbf`，PR #59） |
| PR | https://github.com/zhengcb81/StockInfoDownloader/pull/15 |

## 二、本切片交付内容

1. **规范同步**：`tools/anti_trick_gate_spec/` = 11 个生产 `.py` + `spec_manifest.json` + `README.md` 逐字节同步（不含 `tests/`），`verify-manifest --expected-version 2.0.0` = `valid: true`。
2. **静态质量链**：全规则 `ruff check`（398 条历史 F401/F841/F811/F541/E402 清零）、`compileall -q src`、`mypy --python-version 3.10 src`（88 文件 0 error；CI 用全包 `src/stockinfo_dl`）。基线重算为 `s6-static-baseline/2`（89 源文件 / 179 内部边 / 0 环），`--no-slack` + `baseline-diff` 均通过。
3. **双平台覆盖聚合**：`run_offline_ci.py` 只采集本平台 `s6-pytest-evidence/3`；新增 `coverage_aggregate` Job 合并双平台 artifact 后执行**一次** `coverage --repo-root . --platform linux --platform windows`；`release_verified` 依赖该 Job。
4. **脱敏与轮转**：`logger.redact` 32/32 向量 0 泄露 + 4/4 正例零误伤；logger 根锚定 `stockinfo_dl`（`stock_downloader` 为共享 handler 列表的转发别名）；新增 `observability/durable_log.py`（JSONL + 跨进程锁 + `fsync` + 轮转 + 双目录回退 + `EDEADLK`/换名竞态处理）并**接入 `entry_logging` 的运行时事件通道**（配置 `SID_DIAGNOSTIC_LOG_DIR` 即写入 `entry` 事件，未配置则完全 no-op），由 `tests/contract/test_rollover_durability.py` 绑定 R01–R05。
5. **适配器与交付链**：清 `company_wiki_adapter_cli.py` 静默 `pass`；`config_failure` 判定前移（畸形载荷不再遮盖原始配置原因）；`ConfigError` 归入不可重试；`feedback_publish.py` 捕获 `sqlite3.Error`/`KeyError` 并保链；`mapping.py` 补 `exc_info=True`；B-04 无可见控制台窗口断言。
6. **入口 bootstrap**：`observability/entrypoint.py::bootstrap` 绑定 4 个 CLI 入口 + 3 个 `src/*` 兼容入口（AT-14 零命中）。

## 三、机检回执（冻结候选）

| 命令 | 结果 |
| --- | --- |
| `verify-manifest --expected-version 2.0.0` | `valid: true` |
| `ruff check --no-cache src main.py tests tools` | `All checks passed!` |
| `compileall -q src` | exit 0 |
| `mypy --python-version 3.10 src` | `Success: no issues found in 88 source files` |
| `scan --strict --no-slack --zero-rule AT-11 --zero-rule AT-13 --zero-rule AT-14` | exit 0；`new_issues=[]`、`slack_findings=[]`、`zero_rule_violations=[]` |
| `baseline-diff --old <d1322c8 基线> --new tools/s6_source_baseline.json` | `valid: true` |
| `ci-contract --config ci_contract.json` | `valid: true` |
| `git grep -E "bounded_discovery_empty|totalRecordNum.*disagrees with|调用者可增加但不能移除" -- src/stockinfo_dl/` | 0 命中 |

## 四、双平台回执

- GitHub Actions：`codex/release/p3-r09-sid-20261205` 矩阵 **success**（Ubuntu + Windows + `Joint Linux + Windows coverage`：`issues: []`，`runtime_skips=0`）。
- 本地 Windows 全量：711 passed / 0 skipped / 11 deselected。
- 本地 WSL Ubuntu 24.04（Python 3.12.3）：705 节点全执行 / 0 skip；仅两个 WSL 环境相关节点除外（Windows 创建的 `.git` 链接、`python -I` 需系统安装），原生 CI 不受影响。

## 五、已披露的偏差（不掩盖）

1. **一次 CI 重跑**：`test_expired_deadline_makes_no_http_request_at_all` 首轮在 ubuntu-latest 失败一次（1 ms 预算必须早于首个请求到期，属既有时间竞态，与本卡改动无关；本地 Windows/WSL 均通过），`rerun-failed-jobs` 后通过。
2. **施工卡命令模板差异**：卡内 `scan` 示例省略了本仓必需的 `--storage/--machine-entry/--root-logger/--bootstrap-fn/--source main.py`，且卡内 `tests/contract/test_runtime_gate_relaxation.py` 在本仓不存在（实际为 `tests/unit/test_sid_runtime_closure.py`）。本仓以 `tests/contract/test_anti_trick_gates.py` 与 CI 的全参数调用为准（同上表 `scan` 行）。
3. **`.gitignore` 的 `*.json` 误伤**：`spec_manifest.json` 与 `ci_contract.json` 首次未入树，被 CI `missing-manifest` 捕获后按既有 `s6_source_baseline.json` 方式显式纳入。
4. **WSL 环境限制**：见第四节；权威回执为 GitHub Actions。

## 六、未触碰（边界确认）

- 未回退 `SID-G01..G08` 已合入行为，`SID-G09..G13`（SSRF 白名单 / 路径穿越 / 字节与超时预算 / 单一 Owner / `sec_code`）未改动，相关回归全绿。
- 未改动 CWP 消费的公开 CLI 参数与返回协议；未发起真实巨潮/交易所下载。
- 未改动 `company-wiki` 与 SID 主 checkout（两仓现有未提交项均为本卡之前已存在的未跟踪文件）。
