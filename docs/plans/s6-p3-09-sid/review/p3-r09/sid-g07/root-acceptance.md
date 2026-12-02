# SID-G07 发布验收 · 2026-12-02

StockInfoDLSimple 使用 GitHub 仓库 `StockInfoDownloader` 的 `v2-clean-rewrite` 分支发布。此卡只改其财报标题与归属期识别。原分发记录与两轮作者侧独审见[交接](handoff.md)。

- 产品和测试冻结于 `46d088aa311b322f3571b78580be57737d909a54`。[PR #7](https://github.com/zhengcb81/StockInfoDownloader/pull/7) 合入发布分支为 `d7fa4b13a1094bb11c7135b1faa77d8594d87226`。
- 原作者源码 `3ae88674458697c8957eb99f368d41a583825054` 独审通过。总控在证据头 `d5dec9c68d76a8eea41cdb19839d2a8ccab746f1` 独立复跑 83/83 后，增加七组确实失败的新反例，另有十二条对照通过。新增用例中两条实走 `sid-cwp-adapter discover`。
- 根因是季度简写在任意文本中都会匹配、年范围识别与简写分别维护、无明确年份的调整公告按当前发布窗口推年。最终复用同一语法识别季度简写和年范围，将只有名称含 Q3 的年报保留为年报，将 Q10 和跨年范围保持未知，将无期次年的调整件留作有待查证的材料。保留真实 A 股报告、原适配器五元组、旧 provider wire。
- 冻结源码本机 88/88，真实离线入口覆盖年报、半年报、季报、正常与歧义输入。本次测试临时根已清理，生产端口与真实供应商无调用。
- 独立复验：ROOT 核对了同一冻结源码的差异，独立重跑同四组 88/88，工作区临时根已恢复。
- Windows 与 Ubuntu 的正式合同、离线全量及独立 wheel 安装入口均成功。[精确源码 CI](https://github.com/zhengcb81/StockInfoDownloader/actions/runs/46984644621)

从独立检出的 `PYTHONPATH=src` 执行：

```text
python -B -m pytest -o 'addopts=-m "not live"' -p no:cacheprovider -p no:benchmark --basetemp <临时根> tests/unit/test_s6_report_period_titles.py tests/unit/test_cninfo_api_fixture_contract.py tests/unit/test_company_wiki_adapter.py tests/unit/test_company_wiki_adapter_cli.py
```

此凭证只关闭 SID-G07。本仓整卡的其他业务门禁和开发工具更新继续分别验收。
