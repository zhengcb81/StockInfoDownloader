# S6 P3-09 SID 发布接口与传输归属

## 2026-12-04 · 模块定向检查与发布批次

执行[S6 总控规则](https://github.com/zhengcb81/company-wiki/blob/master/docs/plans/ecosystem-quality-audit-2026-11-27/priority-and-dispatch-20261202.md#模块提交与批次发布)。本仓版本和测试入口如下。

- 普通 PR 用 `python .github/scripts/ci_scope.py test --base <基线>`，模块烟测为 `tests/unit/test_provider_error_contract.py`，并加原问题回归和直接受影响的公开合同。首轮以目标分支为基线，返工以最近已验证候选为基线，保留上轮失败组。目标基线、测试输入、共享依赖或公开接口变动时，重验受影响部分。用已安装的批量、供应商适配和反馈命令复验精确证券、期次、明确错误及冷读原尝试。CWP 适配入口的字段、预算、字节或错误协议变化时加真实 CWP 消费合同。原件、请求次数和费用对照使用同一原运行。
- 发布负责人以 `v2-clean-rewrite` 为正式基线，推送 `codex/release/**` 上的冻结候选，由 [`ci.yml`](../../../.github/workflows/ci.yml) 跑一次全量。该入口使维护线可独立验收，以同一 release job 签发回执。用 Python 3.12 的 Windows、Ubuntu 完成离线清单和实体 wheel 空目录安装、冷读。定向与全量使用一致的运行时、UTF-8 进程边界和夹具条件。
- 引用成功批次的运行链接、受测候选、输入指纹、用例范围、平台及相关对端版本。实际输入相同且成功回执覆盖所需范围时，沿用冻结批次，包括同一覆盖的普通检查、受测内容相同的合并以及纯计划、交接更新。回执缺失或覆盖不同则补验缺项；失败或取消记录用于分诊。
- 当前 PR 工作流仍以 PR 目标分支为自动选择基线。owner 可用 `--base` 指明最近已验证候选，并以 `--target` 或 PR 的 `S6-Tests:` 补入对应的公开用例。现有 `receipt.py` 已可复用同发布线的等价成功全量回执，跨普通检查与发布的自动去重待另行接线。纯本仓 PWF 修改走说明检查。

发布基线 `e9c93d6aa41c3e46fb59a2db34c570263f916593`，GitHub 的 `StockInfoDownloader:v2-clean-rewrite`。原动作账簿与 SQLite 单 owner 已由上一个 P3-09 交付。继续使用本仓发布支线。

| 节点 | 施工与验收 |
|---|---|
| A | 从同一发布接口复现 Org ID 第二套 HTTP 与隐式配置退回。保留现有同 owner 的收据、日志和预算。 |
| B | 固定 PEP 621 的 src 包与 batch、provider adapter、feedback owner 三个命令，保留既有调用方式。通过纯代码／真实 transport／日志与存储 owner 的方向切边。 |
| C | 两平台离线套件，实体 wheel 从空目录运行并冷读真实失败，核对 P0 的中断与截断保护以及现有 CWP 消费入口。 |

## 当前交接

A/B/C 本地验收、独立复核、同版双平台托管和实际安装均通过，源码已并入远端 `v2-clean-rewrite`。当前版本和验收记录见 [progress.md](progress.md)。

## SID-G02–G05

公告发现切片已正式并线。精确候选、覆盖证明、边界场景与 CWP 组合验收见 [发现切片](../s6-g8-sid-pages/task_plan.md#验收与发布)。
