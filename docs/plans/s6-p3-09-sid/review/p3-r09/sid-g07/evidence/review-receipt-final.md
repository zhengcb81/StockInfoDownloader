# SID-G07 复审返修复核回执（独立复审员）

- 仓库：`C:/Temp/s6a/sid-r09`
- 分支：`codex/s6-p3-r09-sid-remediation`
- 基线：`f7b5493121ebd5cd0bb730b21800bc6894b81f65`
- 初审候选：`e035a738251ace9f30fad2852590b2a4cb1a39f6`（已 APPROVED）
- 复审候选 HEAD：`3ae88674458697c8957eb99f368d41a583825054`
- 门禁：`SID-G07`（`p3-runtime-gate-relaxation.md` 第 140 行）
- 复核时间：2026-12-02

## 结论

**VERDICT: APPROVED**

F1/F2/F3/F5 均已真实修复且未发现功能回归；F4 维持未修（作者已接受，非本次范围）。安装包收据可复现且与候选代码逻辑一致。仅有两处 LOW 级"证据/测试严格性"建议，不构成阻塞。

## 一、仓库与 diff 边界

```
$ git rev-parse HEAD
3ae88674458697c8957eb99f368d41a583825054

$ git rev-parse --abbrev-ref HEAD
codex/s6-p3-r09-sid-remediation

$ git diff --stat e035a738 3ae8867
 src/stockinfo_dl/domain/report_metadata.py | 32 ++++++++++--
 tests/unit/test_s6_report_period_titles.py | 82 +++++++++++++++++++++++++++++-
 2 files changed, 110 insertions(+), 4 deletions(-)

$ git status --porcelain --untracked-files=all | grep -v "docs/plans/s6-p3-09-sid/review/"
CLEAN: only author evidence untracked
```

- HEAD 正确；diff 仅命中 `report_metadata.py` 与测试文件，无越界改动。
- 未跟踪文件全部为 `docs/plans/s6-p3-09-sid/review/p3-r09/sid-g07/evidence/*`（作者证据），符合预期。
- 本次复核全程未修改仓库任何已跟踪文件；临时文件均在 `C:/Temp/s6a/sid-r09-g07/review2-tmp/`。

## 二、目标测试

命令（与要求一致）：

```
cd C:/Temp/s6a/sid-r09 && PYTHONPATH=C:/Temp/s6a/sid-r09/src \
  C:/Miniconda/python.exe -B -m pytest -q \
  tests/unit/test_s6_report_period_titles.py tests/unit/test_cninfo_api_fixture_contract.py
```

实际输出：`..............................................................  [100%]`，退出码 `0`。

注意：`pytest.ini` 的 `addopts` 已含 `-q`，命令行再传 `-q` 会叠加为 `-qq`，**抑制末尾汇总行**（所以原始命令看不到 “62 passed”）。以 `-o addopts="-m 'not live'"` 清空后重跑，得到明确汇总：

```
62 passed in 6.74s        (EXIT=0)
```

与作者声称的 62 passed 一致。

## 三、独立探针（不复用作者测试）

脚本：`C:/Temp/s6a/sid-r09-g07/review2-tmp/probe.py`（28 项断言，全部 PASS，EXIT=0）。

| 场景 | 期望 | 实测 | 结果 |
|---|---|---|---|
| `2024-2025年年度报告` | year=None，basis=`ambiguous_year_range` | None / ambiguous_year_range | PASS |
| 同上 `report_metadata` 五元组 | 第 2 位 None | `('annual_report', None, 'annual_report', 'FY', False)` | PASS |
| `关于投资者关系活动记录表中报告的公告` | kind=`other` | other（非 semi） | PASS |
| `第一季度报告` + `filing_date=date(2025,4,28)`（date 对象） | 不抛异常，year=None | year=None，basis=unknown，无异常 | PASS |
| `第二季度报告` + 2025-08-31 | year=None | None / unknown | PASS |
| `第四季度报告` + 2026-01-31 | year=None | None / unknown | PASS |
| `２０２４年年度报告` | 2024 | 2024 / annual_report | PASS |
| `２０２４Ｑ３报告` | 2024/Q3 | 2024 / Q3 | PASS |
| `第一季度报告` + `20250428` | 2025/Q1 | 2025 / Q1，basis=category_and_filing_date | PASS |
| `第一季度报告` + `2025/04/28` | 2025/Q1 | 2025 / Q1，basis=category_and_filing_date | PASS |
| `2024一季报` | quarterly/2024/Q1 | quarterly_report / 2024 / Q1 | PASS |
| `2024年中报` | semi/2024/H1 | semi_annual_report / 2024 / H1 | PASS |
| `2024Q3报告` | quarterly/2024/Q3 | quarterly_report / 2024 / Q3 | PASS |
| 回归：`2024年年度报告（2023-2024年数据）` | 仍 2024 | 2024 / annual_report / title | PASS |
| 回归：`2024年半年度报告` | 2024/H1 | 2024 / H1 | PASS |
| 回归：`2024年中期报告` | semi/H1 | semi_annual_report / H1 | PASS |
| 回归：`2024年中报告` | 非 semi | other | PASS |
| 回归：`2024-2024年年度报告`（同年区间） | 2024 | 2024 / title | PASS |
| 回归：str 日期正常路径 `2025-04-15` | 2025/Q1 | 2025 / Q1 | PASS |
| exact 模式 `filter_page`（2025 命中） | 命中 9200000099 | 命中 | PASS |
| exact 模式 `filter_page`（2024 不命中） | 空 | [] | PASS |

## 四、公开入口与 exact 回退

```
$ pytest -o addopts="-m 'not live'" tests/unit/test_s6_report_period_titles.py -k public_discover -q
2 passed, 50 deselected in 5.78s        (EXIT=0)
```

exact 模式回退已由探针 `filter_page` 双向验证（2025 命中、2024 不命中），与作者新增用例 `test_exact_mode_uses_the_same_category_and_date_fallback` 结论一致。

## 五、最终安装包收据

收据：`C:/Temp/s6a/sid-r09-g07/installed-entry-receipt.json`

| 检查项 | 结果 |
|---|---|
| `installed_package` 指向 `venv-final` site-packages | ✅ `...\venv-final\Lib\site-packages\stockinfo_dl\__init__.py` |
| wheel SHA256 与 dist-final 一致 | ✅ 实测 `b5e2688e38a6520b8d626e67b76687141c32dcb832cdd75affdf44c387b32c11`，与收据相同 |
| 三个 kind `exit_code` | ✅ 均 0 |
| `failures` | ✅ `[]` |

安装源码 vs `git show 3ae8867:src/stockinfo_dl/domain/report_metadata.py`：

```
$ cmp <install>/.../report_metadata.py git_report_metadata.py
differ: byte 39, line 1
```

差异原因已定位：**安装包文件为 CRLF 行尾，git blob 为 LF**（244 行 × 1 字节 = 244 字节差，9148 vs 9392）。`diff --strip-trailing-cr` 无任何输出，说明**逐行内容完全相同**（仅行尾归一化差异），Python 语义无差别。见 LOW-2。

自行重跑（只读 `wheel-root-final`，未写仓库）：

```
SID_G07_WHEEL_SRC=.../wheel-root-final/wheel-src \
SID_G07_VENV=.../venv-final \
SID_G07_WHEEL=.../dist-final/stockinfo_dl_simple-2.0.0-py3-none-any.whl \
C:/Miniconda/python.exe -B run_installed_entry.py
EXIT=0，stderr 空
```

重跑生成的收据与作者原件 `diff` **逐字节相同**（`RECEIPT-IDENTICAL`）。运行前已备份作者收据；运行后内容一致，作者证据未被实质改变。

## 六、返修 diff 新风险审查

- **年份区间正则** `_YEAR_RANGE_RE`：`(?<!\d)(YEAR)\s*[-–—~～至]\s*(YEAR)(?=年?REPORT_TOKEN)`，仅当区间后紧跟报告词且两端年份不同才触发。已验证 `2024年年度报告（2023-2024年数据）` 仍取 2024，未误伤。`2024-2024年年度报告` 落入正常 title 路径取 2024。**无回归**。
- **`中报(?!告)`**：`2024年中报` 仍判 semi；`中报告` 不再误判。`半年度报告`/`半年报`/`中期报告` 由独立分支覆盖。**无回归**。
- **`isinstance` 守卫**：仅对非 str 提前返回 None；str 正常路径行为不变（探针 `2025-04-15` 验证）。**无回归**。
- **协议/依赖**：`_SEMI_TOKENS` 已删除且无外部引用（仅旧 `.pyc` 命中）；`year_basis` 消费方仅测试与模块自身，新增枚举值 `ambiguous_year_range` 未破坏生产调用方；`as_tuple()` 五元组形状不变。

## 七、Findings

| 编号 | 严重度 | 位置 | 描述 | 建议 |
|---|---|---|---|---|
| LOW-1 | 低 | `tests/unit/test_s6_report_period_titles.py:425` | 断言由 `f"filing_date={filing_date}"` 弱化为 `"filing_date="`。因参数含 `20250428`/`2025/04/28`，evidence 存规范化 ISO 值，故放宽；但连带不再校验其他正常日期的具体值。 | 改为断言规范化日期，如 `"filing_date=2025-04-28" in evidence`，保留精度。 |
| LOW-2 | 低 | `venv-final/.../report_metadata.py` vs git blob | 严格 `cmp` 因 CRLF/LF 不一致，非任务字面意义的"逐字节一致"；内容 `diff --strip-trailing-cr` 完全相同。 | wheel 构建统一 LF，或在收据中注明"内容一致（行尾归一化）"，避免歧义。 |
| INFO-1 | 信息 | `report_metadata.py:139` | 跨年年度报告改为 year=None 会改变 `filter_page` 过滤结果（原取末位年）。此为 F1 预期修复，下游需知悉。 | 无需改动；在下游说明中记录行为变化。 |
| INFO-2 | 信息 | `_YEAR_RANGE_RE` | 以"至"分隔（`2024至2025年年度报告`）已被正则覆盖，但作者测试无显式用例。 | 可选补一条参数化用例。 |
| — | — | `report_metadata.py:48` | F4：`调整后` 仍不在 `_AMENDED_TOKENS`（确认未修）。 | 作者已接受，非本次范围。 |

## 八、明确回答

- **F1 是否真的修复且无回归？** 是。新增 `ambiguous_year_range` 分支，跨年标题 year=None、basis 正确、evidence 保留两端；正常单年标题（含正文含区间的 `2023-2024年数据`）仍取正确年，无回归。
- **F2 是否真的修复且无回归？** 是。`中报(?!告)` 使 `中报告` 判 other，正常 `中报`/`半年度报告`/`中期报告` 仍判 semi，无回归。
- **F3 是否真的修复且无回归？** 是。exact 模式回退、Q2/Q4、全角数字、`YYYYMMDD`、年份区间均已补测并通过；原有 62 项全绿。
- **F5 是否真的修复且无回归？** 是。非 str 入参安全返回 None，不再抛 `AttributeError`；str 正常路径不变。
- **是否有新漏测/越界/协议变化？** 无越界（diff 仅两文件）、无破坏性协议变化（五元组不变，basis 仅新增取值且无生产穷举消费方）。仅 LOW-1 测试断言弱化、LOW-2 行尾严格性两点建议，以及 INFO-1 行为变化需下游知悉。

## 九、总结（≤300 字）

复审候选 `3ae8867` 边界干净：diff 仅 `report_metadata.py` 与测试文件，未跟踪项全为作者 evidence。目标测试 62 passed（退出 0；注意 ini 自带 `-q`，叠加 `-qq` 会吞掉汇总行，需清空 addopts 才见 “62 passed”），公开入口 2 passed。28 项独立探针全过：跨年区间 year=None/`ambiguous_year_range`、`中报告`→other、date 对象不抛异常、Q2/Q4 无年、全角与 `YYYYMMDD`/斜杠回退、三例历史行为及 `2023-2024年数据` 回归均正确。安装收据 SHA256 一致、三 kind exit 0、failures 空，自跑 `run_installed_entry.py` 退出 0 且生成收据与原件逐字节相同；安装源码与 git 版仅 CRLF/LF 行尾差异，内容完全相同。F1/F2/F3/F5 确已修复且无回归，F4 维持未修（作者接受）。仅两处 LOW 建议（测试断言弱化、行尾严格性）与一条下游行为变化提示。**结论：APPROVED。**
