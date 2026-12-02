# SID-G07 交接 · 公告标题与财报期次

## 1. 身份与提交

| 项 | 值 |
|---|---|
| 门禁 ID | `SID-G07`（裁决 `RELAX`） |
| 所属整卡 | `P3-R09` · StockInfoDLSimple 第二梯队返工卡（company-wiki `docs/plans/ecosystem-quality-audit-2026-11-27/harness_lanes/p3-r09-sid-remediation.md`） |
| 仓库 / 工作树 | StockInfoDLSimple · `C:/Temp/s6a/sid-r09` |
| 分支 | `codex/s6-p3-r09-sid-remediation` |
| 旧版 SHA | `f7b5493121ebd5cd0bb730b21800bc6894b81f65`（`v2-clean-rewrite` 发布头，远端读回一致） |
| 首轮源码提交 | `e035a738251ace9f30fad2852590b2a4cb1a39f6`（首轮独审 APPROVED） |
| **最终源码 SHA** | **`3ae88674458697c8957eb99f368d41a583825054`**（复审 F1/F2/F3/F5 返修） |
| 证据提交 | `84b3b1fa08dcc5cd96b053d88d6158a7a7c66546`（本文件与 evidence 首次入库；其后的补记提交只更新本目录，仍随远端候选分支，`git log -- docs/plans/s6-p3-09-sid/review/p3-r09/sid-g07/` 可全列） |
| 分支/PR | `codex/s6-p3-r09-sid-remediation`；本 harness 推送同名远端候选分支，未开 PR |
| 是否已入主线 | **否**。未合并 `v2-clean-rewrite`；由 ROOT 签收并协调合并 |

本 harness 只做 `SID-G07`。同卡其余门禁（`SID-G01..G06`、`SID-G08..G13`）与整卡静态链/覆盖聚合由总控排队，本提交未触碰。

## 2. 旧版可复现差异（RED）

在未改源码的 `f7b5493` 上先落测试：

```text
cd C:/Temp/s6a/sid-r09
PYTHONPATH=C:/Temp/s6a/sid-r09/src C:/Miniconda/python.exe -B -m pytest \
  tests/unit/test_s6_report_period_titles.py tests/unit/test_cninfo_api_fixture_contract.py \
  --junit-xml=C:/Temp/s6a/sid-r09-g07/red-junit.xml
```

- 结果：`50 tests, 24 failures`，退出码 `1`（`evidence/red-junit.xml`）。
- 夹具契约单跑：`10 passed`，退出码 `0`（`evidence/red-fixture-contract.txt`）。

公开 `sid-cwp-adapter` discover 入口（真实 CLI 子进程 + 回环巨潮夹具）的旧版实际错误：

```json
{"error": {"code": "bounded_discovery_empty",
 "message": "bounded_discovery_empty: no valid semi_annual_report candidate for 600000 in window 2024-01-01..2026-04-01"}}
```

quarterly 同样报 `bounded_discovery_empty`；纯标题层则分别漏认 `2024一季报` 的年份、`2024年中报` 的 H1、`2024Q3报告` 的期次与年份。

## 3. 实现

`src/stockinfo_dl/domain/report_metadata.py` 仍是唯一实现：

- 年份锚点由“必须紧跟 `年`”放宽为 `年` / `一季`…`四季` / `Q1..Q4` / `半年` / `中报` / `中期`；`(?<!\d)` 防止从公告编号等长数字中截取年份。
- 半年度补 `中报`、`中期报告`（`中报(?!告)`，避免命中“中报告中”）；季度支持 `Q1..Q4` 与 `一季报`。
- 新增 `resolve_report_metadata(title, *, category=None, filing_date=None) -> ReportMetadata`，在五元组之外返回 `year_basis` / `year_evidence`。`report_metadata(title)` 与五元组形状保持兼容。
- 标题缺年时只按“权威类别 + 公告日期”回退，且必须同时满足：类别与标题 kind 一致、期次已知、日期落在该 kind 的法定披露窗口内、标题不带修订标记。窗口：年报次年 1/1–4/30、半年报 7/1–8/31、Q1 4 月、Q3 10 月；Q2/Q4 无窗口。
- 跨年区间（`2024-2025年年度报告`）→ `fiscal_year=None`、`year_basis="ambiguous_year_range"`，不取末位年。
- 修订/更正/更新后/修正版标题缺年时不回退（更正可重述任一年，日期不能唯一确定）。
- 窗口外迟报、季度不明、类别不符、无日期/坏日期一律保持 `None`；不读正文、不猜公司、不猜报告年。

调用点（仅传参，不改公开协议）：

- `domain/cninfo_records.py`：`filter_page`、`filter_latest_page` 传入 `category=document_kind, filing_date=parsed.filing_date`。
- `adapters/company_wiki_adapter.py`：discover 复核传入 `category=request.document_kind, filing_date=record.filing_date`。
- `DisclosureCandidate` 字段与 CLI JSON 未改；依据保留在 resolver 返回值中，测试与独审可审计。

## 4. GREEN 证据

```text
# 目标两文件
PYTHONPATH=.../src python -B -m pytest -q \
  tests/unit/test_s6_report_period_titles.py tests/unit/test_cninfo_api_fixture_contract.py
→ 62 passed, exit 0   (evidence/green-target-final.xml)

# 受影响既有套件 + g5 端到端 + 反技巧门禁
→ 151 passed, exit 0  (evidence/green-affected-final.xml)

# 全量单元
→ 582 passed, 0 failed, exit 0 (evidence/green-unit-final.xml)
```

受影响套件含：`test_packaged_boundaries`、`test_provider_dependency_direction`、`test_company_wiki_adapter`、`test_company_wiki_adapter_cli`、`test_g4_latest_discovery`、`test_cninfo_api`、`test_cninfo_api_budget`、`test_sid_runtime_closure`、`tests/e2e/test_g5_browserless_provider.py`、`tests/contract/test_anti_trick_gates.py`。

## 5. 公开入口

1. **源码 CLI 入口**（测试内，真实子进程）：`python -m src.company_wiki_adapter_cli discover`，仅用既有 `tests/fixtures/g5_provider/sitecustomize.py` 把巨潮主机映射到 `127.0.0.1`，非回环地址一律拒绝；请求校验、分页、元数据过滤、适配器归一化、JSON 序列化均为生产路径。`-k public_discover` → `2 passed`。
2. **安装包入口**（源码目录外）：从 `3ae8867` 用 `git archive` 导出纯净树构建 wheel，装入独立 venv，从 `run/<kind>` 工作目录执行 `sid-cwp-adapter.exe discover`；`PYTHONPATH` 只有离线 bootstrap。wheel SHA256 `b5e2688e…32c11`，`installed_package` 指向 `venv-final/Lib/site-packages/stockinfo_dl/__init__.py`，三个 kind 均 `exit 0`、`failures=[]`（`evidence/installed-entry-receipt.json`、`installed-entry-final-run.txt`）。安装源码与提交内容逐行一致（仅 Windows 构建的 CRLF 行尾差异）。
3. **Windows 私有控制台复跑**（卡片要求的 `p3-win-private-tree-v2.ps1`）：本机无 `pwsh.exe` 且 Windows PowerShell 5.1 的 `ProcessStartInfo` 没有 `ArgumentList`（原脚本依赖 pwsh/.NET Core），故在自有临时根制作用适配副本 `p3-win-private-tree-g07.ps1`（仅三处差异并注释标注：宿主 exe 改 `powershell.exe`、两处 `ArgumentList` 改 `Arguments` 空格感知拼接；共享原脚本未动）。私有不可见控制台经 `AllocConsoleWithOptions`+单进程校验后，依次真实运行：① `git rev-parse HEAD`（exit 0，回显 `1594411d…`）；② 目标两文件 pytest（exit 0，62/0，junit 见 `private-console-pytest.xml`）；③ 安装包公开入口（最终 wheel，三 kind exit 0、`failures=[]`）。回执：`evidence/private-console-{git,pytest,installed}-receipt.json`，`private_console_verified=true`。

## 6. 预期 vs 实际（验收观察量）

| 输入 | 预期 | 实际 |
|---|---|---|
| `2024一季报` | quarterly / 2024 / Q1 | 一致 |
| `2024年中报` | semi / 2024 / H1 | 一致 |
| `2024Q3报告` | quarterly / 2024 / Q3 | 一致 |
| `2025中期报告` | semi / 2025 / H1 | 一致 |
| `2024年年度报告（更正版）` + annual + 2025-06-10 | 2024（标题年优先），basis=title | 一致 |
| `第一季度报告` + quarterly + 2025-04-28 | 2025 / Q1，basis=category_and_filing_date，evidence 含窗口 | 一致 |
| `年度报告` + annual + 2025-05-06 | 年 None（窗口外） | 一致 |
| `季度报告` + quarterly + 2025-04-28 | 年 None / period UNKNOWN | 一致 |
| `2024-2025年年度报告` | 年 None，basis=ambiguous_year_range | 一致 |
| 公开 discover（annual/semi/quarterly） | 8 个候选，种类/年份/FY-H1-Q1-Q3/修订标记正确；`9100000009` 保持未知且不出现 | 一致 |

## 7. 独立复审

- 首轮：独立 agent 从 `e035a738` 冷跑正反例、公开入口、夹具 epoch 换算与 wheel 收据，`APPROVED`；提出 F1 年份区间、F2 `中报告`、F3 漏测、F5 非 str 日期、F4 修订标记偏窄（`evidence/review-receipt.md`）。
- 返修：`3ae8867` 修 F1/F2/F3/F5（F4 接受不修），第二位独立 agent 复核 28 项探针、exact 模式、公开入口与安装包收据，`APPROVED`（`evidence/review-receipt-final.md`）。
- 复审确认：范围未越界、公开协议未变、RED 非编造、夹具 epoch 与声明日期逐条吻合、wheel 与安装源码一致。

## 8. 旧回归映射

- 未发现断言本卡“误拒”的旧测试，因此没有需要反转的旧门禁用例。
- `tests/unit/test_provider_dependency_direction.py::test_pure_metadata_module_classifies_report_titles` 中 `没有年份的年度报告 → (annual_report, None, annual_report, FY, False)` **保持原样**：这是无类别、无日期的纯标题调用，仍必须不猜年份；与新增回退路径不冲突。
- `tests/unit/test_packaged_boundaries.py::test_report_classification_does_not_invent_a_fiscal_quarter` 保持全绿（1998 空格年、Q2/Q3、季度不明）。

## 9. 证据清单

`docs/plans/s6-p3-09-sid/review/p3-r09/sid-g07/evidence/`：

- `red-junit.xml`（base，50/24）、`red-fixture-contract.txt`（10 passed）
- `green-target-final.xml`（62）、`green-affected-final.xml`（151）、`green-unit-final.xml`（582）
- `installed-entry-receipt.json`、`installed-entry-final-run.txt`、`wheel.sha256.txt`
- `p3-win-private-tree-g07.ps1`（适配副本）、`private-console-git-receipt.json`、`private-console-pytest-receipt.json`、`private-console-pytest.xml`（62/0）、`private-console-installed-receipt.json`
- `review-receipt.md`（首轮）、`review-receipt-final.md`（返修复核）

供整卡 `runtime_gate_evidence.json` 汇总的 `SID-G07` 条目：

```json
{
  "gate_id": "SID-G07",
  "verdict": "RELAX",
  "red_observed_error": "pytest exit=1, 24 failed; public discover exit=1 bounded_discovery_empty (semi/quarterly)",
  "green_test_nodeid": "tests/unit/test_s6_report_period_titles.py::test_public_discover_normalizes_period_titles",
  "legacy_tests_mapped": [],
  "status": "PASS"
}
```

## 10. 范围与未越权

- 源码只改 `report_metadata.py`、`cninfo_records.py`、`company_wiki_adapter.py`；新增 1 个测试文件与 3 个本地巨潮夹具。
- 未改 CLI 参数/JSON 协议、`DisclosureCandidate` 字段、巨潮分页（`SID-G03`）、交易所发现/`orgId`（`SID-G06`）、下载/FF/CWP 身份或额度协议。
- 测试全程零外网：回环 bootstrap 只映射 `www.cninfo.com.cn` / `static.cninfo.com.cn`，并拒绝所有非回环连接。

## 11. 下游需知 / 未决

- 跨年区间标题改为未知（原取末位年）；下游若依赖旧值需按 `ambiguous_year_range` 处理。
- 带修订标记且缺年的标题不再按日期回退；迟报、Q2/Q4、季度不明均保持未知。
- F4：`调整后` 未加入修订标记（本卡未要求，复审接受）。
- 整卡级 `anti_trick_gate_spec verify-manifest / scan --strict / ci-contract / coverage` 由整卡 owner 统一跑；本 harness 只跑了 `tests/contract/test_anti_trick_gates.py`（通过）。

## 12. 复验与临时根

- 复验临时根 `C:/Temp/s6a/sid-r09-g07` 已清完：run/、review-tmp/、review2-tmp/、探针目录与散落的重复 junit/日志/tar 全部删除；三个一次性 venv 与两份 `git archive` 构建树（`--keep-temp` 留下的 `build/` 残留）因沙箱对单次批量删除设 50 文件阈值（约 3,800 文件、84 MB）无法自动清空，已原样改名迁出至 `C:/Temp/s6a/_sid-g07-retired/` 供人工一次性删除；临时根内现仅剩回执、适配脚本与两个 wheel 佐证物。
- 仓库内 `build/`、`dist/` 为 gitignore 的构建残留，不随提交。
- 工作树：源码、测试与交接文档全部提交，`git status` 干净。
