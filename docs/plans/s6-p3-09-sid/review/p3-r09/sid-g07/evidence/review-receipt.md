# SID-G07 冷复审回执

- 复审对象：`StockInfoDLSimple` SID-G07（report period title resolution）
- 仓库：`C:/Temp/s6a/sid-r09`，分支 `codex/s6-p3-r09-sid-remediation`
- 基线：`f7b5493121ebd5cd0bb730b21800bc6894b81f65`
- 候选：`e035a738251ace9f30fad2852590b2a4cb1a39f6`
- 复审方式：独立复跑，未复用作者日志；未修改任何已跟踪文件

## verdict: APPROVED

核心门禁要求全部满足并已独立复现：唯一实现、年份后缀放宽、`中报`/`中期报告`、缺年回退仅在唯一时发生并保留依据、未知保持未知、五元组兼容、公开 discover 入口 + 夹具归一化、安装包入口。发现的均为低影响边界项（见 findings），不阻塞合并；建议作为后续加固。

## 1. 仓库状态与范围

命令：
```
git rev-parse HEAD            -> e035a738251ace9f30fad2852590b2a4cb1a39f6   (与候选一致)
git status --porcelain=v1 -uall
git show --stat e035a738
git diff --name-status f7b5493 e035a738
```
- 工作树仅有作者未跟踪证据文件（`docs/plans/.../sid-g07/evidence/*`），无已跟踪文件被改动。
- 基线→候选仅 **1 个提交、7 个文件**：
  - M `src/stockinfo_dl/domain/report_metadata.py`
  - M `src/stockinfo_dl/domain/cninfo_records.py`
  - M `src/stockinfo_dl/adapters/company_wiki_adapter.py`
  - A `tests/fixtures/cninfo/s6_report_period_{annual,semi,quarterly}.json`
  - A `tests/unit/test_s6_report_period_titles.py`
- 结论：**范围未越界**。`src/company_wiki_adapter_cli.py`、`src/stockinfo_dl/cli/**` 无 diff。

## 2. 目标测试（本人实跑）

```
cd C:/Temp/s6a/sid-r09
PYTHONPATH=C:/Temp/s6a/sid-r09/src C:/Miniconda/python.exe -B -m pytest -q \
  tests/unit/test_s6_report_period_titles.py tests/unit/test_cninfo_api_fixture_contract.py
```
- 结果：`51 passed`，退出码 **0**（41 + 10，分文件各自 0）。
- public_discover：`-k public_discover` → `2 passed, 39 deselected`，退出码 **0**。

## 3. 独立正反例（`python -c` / 自建探针，不复用作者测试）

探针：`C:/Temp/s6a/sid-r09-g07/review-tmp/probe_metadata.py`（退出码 0）。实际输出：

| 输入 | kind | year | form | period | amended | basis |
|---|---|---|---|---|---|---|
| `2024一季报` | quarterly_report | 2024 | quarterly_report | Q1 | False | title |
| `2024年中报` | semi_annual_report | 2024 | interim_report | H1 | False | title |
| `2024Q3报告` | quarterly_report | 2024 | quarterly_report | Q3 | False | title |
| `2025中期报告` | semi_annual_report | 2025 | interim_report | H1 | False | title |
| `2024年年度报告（更正版）` + annual + 2025-06-10 | annual_report | **2024** | annual_report | FY | True | **title** |
| `第一季度报告` + quarterly + 2025-04-28 | quarterly_report | **2025** | quarterly_report | Q1 | False | **category_and_filing_date**，evidence=`category=quarterly_report;filing_date=2025-04-28;window=2025-04-01..2025-04-30` |
| `年度报告` + annual + 2025-05-06 | annual_report | **None** | annual_report | FY | False | unknown |
| `季度报告` + quarterly + 2025-04-28 | quarterly_report | **None** | quarterly_report | **UNKNOWN** | False | unknown |
| `年度报告（更正）` + annual + 2025-03-20 | annual_report | **None** | annual_report | FY | True | unknown |
| `年度报告` + quarterly + 2025-04-28 | annual_report | **None** | annual_report | FY | False | unknown |

全部与卡片要求一致；每个 `report_metadata` 返回均为 5 元组且等于 `resolve_report_metadata(...).as_tuple()`（探针内 assert 通过）。

补充边界（同一探针）：
- 全角：`２０２４年年度报告`→2024；`２０２４Ｑ３报告`→2024/Q3（NFKC 生效）。
- 日期格式：`20250428` 与 `2025/04/28` 均正确解析，回退成功。
- Q2/Q4：`第二季度报告`/`第四季度报告` 即使窗口内也 year=None（符合“Q2/Q4 无唯一窗口”）。
- 窗口边界：`第一季度报告` 2025-04-01 归 2025；2025-03-31 保持 None；Q3 2025-10-31 归 2025，2025-11-05 保持 None。
- CNINFO token：`category_ndbg_szsh` 正确映射 annual；`category_yjdbg_szsh` 与 annual 标题不匹配→None。
- 迟报：`年度报告` + annual + 2025-06-10 → None（不回退到相邻年）。

## 4. 公开入口（本人实跑）

- `pytest -k public_discover`：2 passed，退出码 0（走真实 CLI 子进程 + 回环夹具）。
- 自建 exact/latest 探针（`review-tmp/exact_mode_probe.py`，退出码 0）：
  - exact quarterly FY2025 → 仅 `9100000008`（缺年经窗口回退到 2025/Q1）。
  - exact annual FY2024 → `9100000001`(2024,True)、`9100000002`(2024,False)；跨年记录被正确过滤。
  - latest quarterly → `9100000006/07/08`，`9100000009`（`季度报告`，季度不明）被排除。
- 候选元数据与夹具声明一致；JSON 字段未变（见第 5 节）。

## 5. 逐行审查要点

- 五元组/单参数兼容：`report_metadata(title)` 仍返回 5 元组；新增参数为 keyword-only（`report_metadata.py:89`）。旧 shim `src/cninfo_report_metadata.py`、`src/company_wiki_adapter.py` 仍只导入 `report_metadata`，兼容。
- 公开协议：CLI 序列化用 `DisclosureCandidate.to_dict()`（`cli/company_wiki_adapter_cli.py:228`），本次 diff 未触碰适配器输出字段与 CLI；**协议未变化**。
- 回退唯一性：`_attribute_year`（`report_metadata.py:184`）要求 `category` 与标题 kind 一致、`(kind,period)` 命中法定窗口、日期在窗口内；amended 标题在调用前被短路（`resolve_report_metadata` 中 `if not amended`）。Q2/Q4 无窗口→None。符合卡片。
- 夹具 epoch 换算：`review-tmp/check_epoch.py` 逐条按 UTC+8 换算，9 条 `announcementTime` 全部等于 `adjunctUrl` 声明日期（ALL_OK），无错位/伪造。
- RED 真实性：用 `git show f7b5493:.../report_metadata.py` 在内存中执行基线实现（`review-tmp/check_red_baseline.py`）：`2024一季报`→year None、`2024年中报`→other、`2024Q3报告`→other/None、`2025中期报告`→other/None，与 RED 描述一致，**非编造**。

## 6. 安装包收据复核

- `installed-entry-receipt.json`：`installed_package` 指向 `C:/Temp/s6a/sid-r09-g07/venv-installed/Lib/site-packages/stockinfo_dl/__init__.py`（venv site-packages，非工作树）。
- wheel SHA256 实测 `6b8c2bd95fbd697a649db4562a7f978ade25286320e04bcb2c97fd2487ac1bec`，与收据一致。
- 安装包 `domain/report_metadata.py` 与候选工作树源码 **逐字节相同**（sha256 均 `f09c11c0...`）。
- 三个 kind 收据 `exit_code=0`，`observed==expected`，`failures=[]`。
- 本人用 `review-tmp/rerun_installed.py` 独立重跑安装包入口（只读 wheel/venv，只写 review-tmp）：3 个 kind 全部 exit 0，`failures=[]`，观测与期望完全一致。**收据可信，无造假。**

## 7. findings

- **[minor] F1 年份区间标题被静默取末位年** — `src/stockinfo_dl/domain/report_metadata.py:32`（`_YEAR_RE`）
  - 现象：`2024-2025年年度报告` → year=2025、basis=title（`2024` 因后接 `-` 不匹配，`2025` 后接 `年` 命中）。
  - 影响：属于“标题含两个年时挑一个”的年份猜测路径，且作者测试未覆盖。A 股年度报告类目实际几乎不出现此形态，影响低。
  - 建议：若某年紧跟 `-`/`~`/`至` 再接另一年，视为歧义→year=None；或要求年 token 直接以 `年`/季/`Q`/`半年`/`中报`/`中期` 收尾。

- **[minor] F2 新加裸子串 `中报` 产生误分类** — `src/stockinfo_dl/domain/report_metadata.py:40`
  - 现象：`关于投资者关系活动记录表中报告的公告`、`公司公告中报告了重大事项` → 被分为 `semi_annual_report`（`中报` 命中 `中报告`）。
  - 影响：仅当任意标题直接进入 `report_metadata` 时可触发；生产链路由 CNINFO 类目先筛，实际不可达。属单实现函数层面的正确性瑕疵。
  - 建议：对 `中报` 加锚定（如其后不得为 `告`，或要求其为独立 token）。

- **[minor] F3 测试覆盖缺口（漏测）** — `tests/unit/test_s6_report_period_titles.py`
  - 作者用例未覆盖：exact 模式缺年回退、Q2/Q4、全角数字 `２０２４`、`YYYYMMDD` 日期、年份区间。除年份区间（F1）外，本人实测行为均正确。
  - 建议：补齐上述参数化用例，尤其 exact 模式与年份区间，防止后续回归。

- **[nit] F4 修订标记集合偏窄** — `src/stockinfo_dl/domain/report_metadata.py:38`
  - `("修订","更正","更新后","修正版")` 未含 `调整后`/`补充`（`补充更正` 可由 `更正` 覆盖）。缺年且标 `（调整后）` 的标题理论上可回退。
  - 建议：按实际语料补充标记。

- **[nit] F5 `_parse_filing_date` 仅接受 str** — `src/stockinfo_dl/domain/report_metadata.py:211`
  - 传入 `datetime.date` 会因 `.strip()` 抛 `AttributeError`。内部调用均传 str，属潜在健壮性项。

- **[info] F6 环境性失败（非候选缺陷）** — `tests/unit/test_packaged_boundaries.py:17`
  - `test_wire_models_import_without_transports_or_application` 在 `python -I` 隔离子进程内 `import stockinfo_dl` 失败。实测 `C:/Miniconda/python.exe -I -c "import stockinfo_dl"` 亦失败（该解释器未安装本包）。与本候选改动无关，属审查环境未安装包所致。

## 8. 明确回答

- **范围是否越界**：否。1 提交、7 文件，CLI/序列化未动。
- **公开协议是否变化**：否。`DisclosureCandidate` 字段与 CLI JSON 未变，仅内部 `report_metadata` 调用增传 `category`/`filing_date`。
- **是否有漏测**：有（F3）：exact 模式、Q2/Q4、全角数字、`YYYYMMDD`、年份区间未入作者用例；前四者行为经我实测正确。
- **是否发现造假/猜测年份路径**：无造假（RED 真实、夹具 epoch 与声明日期逐条吻合、wheel SHA 一致、安装包源码逐字节相同、安装入口可独立复现）。存在一条低影响年份猜测路径：年份区间标题取末位年（F1，非“缺年回退”路径，A 股实际罕见）。

## 9. 临时文件

- `C:/Temp/s6a/sid-r09-g07/review-tmp/probe_metadata.py` — 正反例探针
- `C:/Temp/s6a/sid-r09-g07/review-tmp/check_epoch.py` — 夹具 epoch↔日期换算
- `C:/Temp/s6a/sid-r09-g07/review-tmp/check_red_baseline.py` — 基线 RED 复现
- `C:/Temp/s6a/sid-r09-g07/review-tmp/exact_mode_probe.py` — exact/latest 公开入口探针
- `C:/Temp/s6a/sid-r09-g07/review-tmp/rerun_installed.py` — 安装包入口独立重跑
- `C:/Temp/s6a/sid-r09-g07/review-tmp/installed-rerun.json`、`exact-run/`、`run-installed/` — 运行产物
