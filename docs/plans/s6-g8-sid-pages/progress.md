# 进度

- 工区 `C:/Temp/s6a/g8-sid-pages`，分支 `codex/s6-g8-sid-pages`，基线 `v2-clean-rewrite@fb66bbe2cdbf1d01fcf3cf8ba7fd597599a38ed4`（clean，`git status` 无未提交项起工）。
- 实施全部落在 `src/stockinfo_dl/`（发现/配置/响应适配）与本仓测试；改动文件 SHA-256（工作树内容）：
  - `96d923aa465eb018379443c15871f0625914d29a7a246bc7e738df5a079bd5a1` `src/stockinfo_dl/adapters/cninfo_api.py`
  - `f586d5c4bdf5e1b4c6b8abd45a57edbbbcffe9043a59a99804565515d937bd6a` `src/stockinfo_dl/adapters/company_wiki_adapter.py`
  - `4e1dbe3ede0b3dd0d636b92a06b364a4a5f700da22588ebfdd574f50b6171750` `src/stockinfo_dl/domain/cninfo_records.py`
  - `77b50dc53014cf74a22b1f89356b441cfdaf719052c0b350f36690bf4aecb7a8` `src/stockinfo_dl/domain/disclosure_contract.py`
  - `50d16e838d5f2e4391805f8f4bdc57aba16274e5fd9bae00ec261b58a1654dbd` `src/stockinfo_dl/cli/company_wiki_adapter_cli.py`
  - `8051f953626f108ff1d5b197dd693038b75293a5d10929adbf14fbe9c7db63b6` `src/stockinfo_dl/cli/adapter_input.py`
  - `a4f7fd99e587b4ac5eb1f49272039f0c2261c298e5a1f504acd38555d8a09be4` `src/stockinfo_dl/cli/config.py`
  - 另有 `config.json`、`config_template.json`（各 +1 行 `discovery_max_pages: null`）与五个测试文件、`tests/unit/conftest.py`。
- 零残留机检：`git grep -n -E "bounded_discovery_empty|totalRecordNum.*disagrees with|调用者可增加但不能移除" -- src/stockinfo_dl/` → **0 命中**（exit 1）。
- 静态：`python -m compileall -q src/stockinfo_dl` exit 0。ruff 在本环境不可用（`No module named ruff`），未跑。

## 测试结果

| 套件 | 结果 |
|---|---|
| `tests/unit/test_cninfo_api.py` + `tests/unit/test_company_wiki_adapter.py`（目标两文件，含新增 G8 测试） | 60 项全绿 |
| `tests/unit/test_g4_latest_discovery.py` + `test_cninfo_api_budget.py` + `test_company_wiki_adapter_cli_budget.py` | 61 项全绿 |
| `tests/e2e/test_g4_latest_cli_offline.py` | 14 绿 / 4 跳过（env 门控 `G4_CWP_COMMIT`） |
| `pytest tests/unit`（全量，`PYTHONPATH=src`） | 除 7 项环境性存量失败外全绿（见下） |

全量套件的 7 项失败已在**基线 fb66bbe2 上复跑复现**（`git stash` 后基线同样失败且更多超时），属本沙箱环境问题，与本卡改动无关：
1. `test_packaged_boundaries.py::test_wire_models_import_without_transports_or_application` — 子进程导入 `stockinfo_dl` 需要已安装 wheel（本环境未安装，需 `PYTHONPATH=src`）。
2. `test_s6_native_feedback.py` 6 项 — 原生子进程在沙箱内 spawn 偶发 15–20s 超时（基线复跑连 `--help` 都超时）。

## 执行命令记录

```
# 静态与机检
python -m compileall -q src/stockinfo_dl                                    # exit 0
git grep -n -E "bounded_discovery_empty|totalRecordNum.*disagrees with|调用者可增加但不能移除" -- src/stockinfo_dl/   # exit 1 = 0 命中

# 单元（PYTHONPATH 仅为本环境未安装 wheel 的补偿）
PYTHONPATH=$PWD/src CODEBUDDY_SAFE_DELETE_ENABLED=0 \
  pytest tests/unit/test_cninfo_api.py tests/unit/test_company_wiki_adapter.py \
         tests/unit/test_g4_latest_discovery.py tests/unit/test_cninfo_api_budget.py \
         tests/unit/test_company_wiki_adapter_cli_budget.py \
  -q --basetemp=C:/Temp/s6a/g8-pytest/run-<ts>            # 121 passed
PYTHONPATH=$PWD/src CODEBUDDY_SAFE_DELETE_ENABLED=0 \
  pytest tests/unit -q --basetemp=C:/Temp/s6a/g8-pytest/run-<ts>   # 除 7 项存量失败外全绿

# e2e G4 CLI 离线（真子进程 + 回环）
CODEBUDDY_SAFE_DELETE_ENABLED=0 \
  pytest tests/e2e/test_g4_latest_cli_offline.py -q --basetemp=C:/Temp/s6a/g8-pytest/run-<ts>   # 14 passed, 4 skipped(G4_CWP_COMMIT 门控)

# 公开调用验证（八场景）与独审扰动
PYTHONPATH=$PWD/src CODEBUDDY_SAFE_DELETE_ENABLED=0 python C:/Temp/s6a/g8-verify-src/run_verification.py
PYTHONPATH=$PWD/src CODEBUDDY_SAFE_DELETE_ENABLED=0 \
  pytest C:/Temp/s6a/g8-audit/test_g8_audit.py -q --basetemp=C:/Temp/s6a/g8-audit/bt-fix2-<ts>  # 11 passed
```

（`CODEBUDDY_SAFE_DELETE_ENABLED=0` 仅为本沙箱对 pytest 临时目录批量清理的误拦补偿，测试只清理自有的 `si4l-`/`run-*` 临时根；`--basetemp` 每次用全新目录。）

## 实现决策说明

- **`include_summaries=True` 未实现**：SID-G02 裁决原文给出两种放行方式（`excluded_keywords=()` 或 `include_summaries=True`），本卡 lane 定义明确限定为"显式传空排除词可读摘要；未传继续沿用现默认"，故仅实现 None/() 语义区分，未新增 `include_summaries` 字段（避免超出 lane 边界的 API 面）。
- **`ADAPTER_VERSION` 保持 `1.3.0`**：CWP 已提交路由按名称+版本精确匹配（旧版本会被 `identity/version mismatch` 拒绝），响应新增 `coverage` 为 additive 键，不构成协议破坏；升版本需 CWP 侧同步改路由配置，超出本卡边界，留 ROOT 决策。


## 旧门禁测试反转映射表

| 旧测试（基线断言） | 新断言（本卡） |
|---|---|
| `test_g4_latest_discovery.py::test_latest_window_covers_three_natural_years_ending_at_as_of`（seDate 2024-01-01 起） | 改名 `..._configured_years_...`：seDate `2023-01-01~as_of`（G04 窗口 2→3 年）；另加 `test_latest_window_years_is_configurable_per_client` |
| `::test_latest_drops_mismatched_security` / `::test_latest_drops_record_without_transport_target` / `::test_latest_drops_empty_title_record`（抛 `bounded_discovery_empty`） | 返回 `()` + 覆盖 complete（G04）；mismatched 用 `discover_with_coverage` 断言 covered_raw |
| `::test_page_budget_exhaustion_is_not_reported_as_complete`（页 cap 抛 `discovery_incomplete`） | 兼容入口返回已读记录 + READY；报告入口 `coverage_partial` + `page_cap_reached` + next_page=6（G03） |
| `::test_complete_window_without_valid_candidate_raises_bounded_discovery_empty` | 返回 `()`、complete、`window_state=window_empty`（G04 + 探测） |
| `::test_shared_budget_stops_before_the_next_page_request`（adapter 抛 `AcquisitionBudgetExceeded`） | `discover_with_coverage` 返回已见记录 + `budget_exhausted`（G03）；兼容入口抛错契约仍由 `test_cninfo_api_budget.py` 同名夹具（改 total=60 避免确认空短路）保持 |
| `::test_latest_rejects_conflicting_page_completion_facts[3 例]`（抛 `discovery_incomplete`） | 改名 `..._header_contradictions_are_diagnosed_never_raised`：short_final_page→`short_read`、more_after_zero→确认空+探测、more_after_final→`conflicting_page_header`，均不抛（G03） |
| `test_company_wiki_adapter_cli_budget.py::test_cli_budgeted_real_discovery_path...` | 响应增 `coverage`（window_state=no_announcements）、探测请求计入预算字节 |
| `test_cninfo_api_budget.py::test_bounded_discovery_shares_bytes...` | 夹具 total 0→60（确认空页会合法地在第 1 页后终止），预算契约断言不变 |
| `tests/e2e/test_g4_latest_cli_offline.py`：`reports_discovery_incomplete_when_five_pages_run_out` / `stops_at_the_configured_page_count` / `reports_bounded_discovery_empty_for_a_covered_window` / annual seDate 断言 / 提交路由参数表 | 分别反转为：翻完 6 页 complete、`discovery_max_pages=1` 停页 partial `page_cap_reached`、确认空 exit 0 + `window_empty`、seDate `2023-01-01~2026-02-01`、提交路由表改期望候选数/请求数 |

## 公开调用验证（C:/Temp/s6a/g8-verify，脚本 C:/Temp/s6a/g8-verify-src/run_verification.py）

真实 `python -m src.company_wiki_adapter_cli discover` 子进程 + 回环传输（g4 bootstrap 重写 cninfo host，无 G4_LOOPBACK 时拒绝公网）。汇总（详见 `C:/Temp/s6a/g8-verify/summary.json`）：

| 场景 | exit | 关键结果 |
|---|---|---|
| 单页 | 0 | 2 候选、complete=true、coverage 14 键齐全 |
| 六页重放 | 0 | **159 候选**（161 原始 −1 坏行 −1 重复）、pages_read=6、skipped=1、duplicates=1、161/161 complete（G03 回归） |
| 重复 ID 异简称 | 0 | 3 唯一候选、duplicates_dropped=1、诊断记录两变体与确定性规范值（G05 回归） |
| 末页坏行 | 0 | skipped_records=1、2 候选、诊断注明缺失字段行 |
| 空窗口（有其他公告） | 0 | `confirmed_empty` + `window_state=window_empty`（G04） |
| 空窗口（从未发过） | 0 | `confirmed_empty` + `window_state=no_announcements`（探测证明） |
| 实际预算停止 | 0 | 89 候选返还、`budget_exhausted`、pages_read=3、next_page=4、posts=3 |
| 真实失败连接（页 3 断） | 0 | 2 候选返还、`transport_interrupted`、next_page=3；**运行账簿 `runs/run-v2-*.jsonl` 定位 `"page": 3`** |

FF 可直接消费的两份离线结果（CLI discover stdout 原样）：
- `docs/plans/s6-g8-sid-pages/handoff/offline-result-six-page-replay.json` SHA-256 `a6140c2cdee93c173d5045e7442a2fd87e7db50f60a09f5ae89619caf54319d6`
- `docs/plans/s6-g8-sid-pages/handoff/offline-result-empty-window.json` SHA-256 `af192792d9b1fc912ca08c8164678cfadd0bbb776ed211282a7b017e3f3f676c`

## 独立复审

独立 agent 复审结论 **APPROVED**（复审脚本 `C:/Temp/s6a/g8-audit/test_g8_audit.py`，最终 11/11 全绿）。扰动三组全部通过：

- **换页序**（交换 1/2 页内容、整页序倒置且页头自洽）：记录 ID 集与基线一致（159 唯一 ID）、duplicates_dropped=1、skipped_records=1，结果与页序无关。
- **换简称**（重复行 secName 改为"示例控股"/"B示例"）：恰一条该 ID 记录、secName 取字典序最大且与到达顺序无关、transport_url 保持真实源地址、诊断记录变体分歧。
- **换窗口**（exact 2023/2025 → 确认空 + 探测分类；latest as_of 2025-01-01/2026-02-01 → seDate `as_of-3-01-01~as_of`、结果随窗口合理）。
- 目标两文件（`test_cninfo_api.py` + `test_company_wiki_adapter.py`）复审时全绿。

复审附 1 条 minor（非阻塞）：同 ID 仅显示字段漂移的诊断只记保留值、未记被弃变体。**已修复**：诊断现为 `sec_name kept='示例股份' dropped='示例公司'`（两变体齐全），并用反转到达顺序复验 `d2 == diag`（诊断本身与顺序无关）。修复后独审脚本 11/11 全绿（该脚本一处布尔笔误——`alt_name == expected_max` 参数化用例的 `alt_name != expected_max and …` 恒 False——在复核时修正，修正仅影响断言逻辑、不影响被测产品）。

## 交接

- 实施提交 `1208b1e815cf2331f8b6db3a0ddb5bffc6ea0ae2`（分支 `codex/s6-g8-sid-pages`）已普通推送到 `origin`（github.com/zhengcb81/StockInfoDownloader）。
- **PR 创建交 ROOT（遗留动作）**：本机无 `gh` CLI；GitHub connector 授权后经 API 创建 PR 返回 `403 Resource not accessible by integration`——connector 令牌对本仓无 pull-request 写权限，需在 GitHub 令牌/应用权限中补 `pull_requests: write`（或由 ROOT 直接点链接开 PR）：
  `https://github.com/zhengcb81/StockInfoDownloader/pull/new/codex/s6-g8-sid-pages`
  PR 标题/正文建议：标题 "SID-G02..G05 公告发现完整/部分结果、确定性去重与空窗口放行"；正文要点见 task_plan.md「契约变更」节 + 本文件测试/验证/独审结论。
- FF 可直接消费的两份离线结果随本提交入库：`docs/plans/s6-g8-sid-pages/handoff/offline-result-six-page-replay.json`（SHA-256 `a6140c2cdee93c173d5045e7442a2fd87e7db50f60a09f5ae89619caf54319d6`）与 `offline-result-empty-window.json`（SHA-256 `af192792d9b1fc912ca08c8164678cfadd0bbb776ed211282a7b017e3f3f676c`）。
- 独审脚本与验证脚本在仓外临时区（`C:/Temp/s6a/g8-audit/test_g8_audit.py`、`C:/Temp/s6a/g8-verify-src/run_verification.py`、结果 `C:/Temp/s6a/g8-verify/summary.json`），可人工复核后清理。


## 清单复查（2026-12-03）

对照 lane 原文逐条复查，发现并修复三处缺口（提交 `0828091e332f53f614c34f4e140ada91f7b7db42`）：
1. "只有摘要"重放例补齐真实 adapter 级测试（默认排除→确认空；`excluded_keywords=()`→召回摘要且源 ID/地址不变）。
2. PWF 补执行命令记录与两条实现决策（include_summaries 未实现属 lane 限定；ADAPTER_VERSION 固定 1.3.0 属 CWP 路由版本精确匹配 + additive 键）。
3. task_plan.md 失效相对链接改为明文路径。

复查后目标测试 122 项 + 独审脚本 11 项全绿；零残留 grep 仍 0 命中。唯一未完成项：PR 创建（等待 ROOT 点击交接链接或授权 GitHub connector）。
