# 进度

- 发布基线已通过 GitHub 和本地 tracking 对照。独立工区 `C:/Temp/s6a/s49`，候选分支 `codex/s6-p3-sid-package`。
- 原主检出存在并行计划编辑和用户未跟踪数据，工作在新的隔离工区进行。
- 三条预期初红见 `C:/Temp/s6a/s49-red.xml`。真实回环 Org ID 精确证券及配置边界通过 `s49-a.xml`。报告年份、Q2 和未知季度的旧问题红证据见 `s49-metadata-red.xml`。
- 实际 86 个源码和兼容入口纳入反技巧检查。运行依赖零环、没有延迟跨模块 import、最大文件 500 行、最大端口 1 方法。保留既有本次执行步骤 ContextVar 观察。
- Ruff 与既有三个类型叶模块通过。两个平台均从独立实体 wheel 的空目录跑通 SID 三命令及两项原失败冷读。wheel SHA-256 `a6a4e4b727de9bf0e88f8ff6f6216e8e7dc2fd900d7102a3f71e39d2160ad19d`。Windows 与 Linux 实际收据 `C:/Temp/s6a/s49-win-final-wheel.json` 与 `C:/Temp/s6a/s49-linux-final-wheel.json`。
- 完整 Windows/Linux 回归使用发布 CI 所定 CWP 版本 `ce89127b6ba1878935e2dd1e17b065e4153c88af`，回环夹具及独立作业目录，后续结果见下列执行收据。
- Windows 正式驱动的 owner 组 588 项通过、11 项按 `live` 标记不选，已保存按节点收据。该次测试输入树 `eb75f8d87bc76ab786c725c57a4740fc8d8e8549`。随后用于交接的源码树 `ff4ff011a7201f20a854126e4371869c7ebaacbe` 只补了无 Playwright 的类型注解兼容与实体 wheel 自检，两系统均已从最终 wheel 复验。
- 本机的 Windows owner 全组耗时 697.85 秒。单独验证引用工具后再按实际节点收据做覆盖比较。Linux 使用三个分隔的原生临时 Git 工区运行同一声明的全量选择，避免挂载盘读取与单次中断丢掉整个组的执行收据。
- Windows 覆盖比较通过，实际 614 个选定节点，零遗漏。收据 `C:/Temp/s6a/s49-win-exact-evidence/`，其中 owner 588 项、引用工具 26 项。Windows 对最终候选的无浏览器安装测试也单独通过。
- Linux 三个原生 Git 工区和单独引用工具的执行收据覆盖全部 608 个选定节点，所有分片通过。覆盖比较无问题，见 `C:/Temp/s6a/s49-linux-final-evidence/`。本地归档缺少 Git 元数据所触发的那条既有路径检查已在真实临时 Git 工区通过。
- 实现提交 `51a43770e2d51482e424ce95aaa983e40afd8e33`。源码检查 `C:/Temp/s6a/s49-final-architecture.json`，最终实体 wheel 收据已记录两次输入失败的同一原运行号以及提供方尝试为零。总控独立核对唯一源包、三个命令、原作用恢复和有限请求口。精确源码的托管 Windows/Linux 及真实 wheel 均通过。已快进远端 `v2-clean-rewrite` 到 `fa2bf873e0efdc049638d39f7e76cb245a0796c7` 并读回。 [同版 CI](https://github.com/zhengcb81/StockInfoDownloader/actions/runs/46261637445)。
- **SID-G07 公告标题与财报期次（RELAX，单卡 harness）** base `f7b5493` 的 `_YEAR_RE` 强求 `年`、半年报不认 `中报`/`中期报告`，公开 discover 对 `2024一季报`/`2024年中报`/`2024Q3报告` 分别丢年、丢 H1、丢期次（RED 50/24，semi/quarterly 报 `bounded_discovery_empty`）。源码 `3ae8867` 放宽年份锚点、补 `中报`/`中期报告` 与 Q1–Q4，仅在“权威类别＋公告日期落在法定披露窗口且标题非修订”时回退，依据随 `resolve_report_metadata` 保留；跨年区间、季度不明、窗口外迟报保持未知。目标 62 项、受影响 151 项、全量单元 582 项全绿；从源码目录外跑安装 wheel `b5e2688e…` 的 `sid-cwp-adapter` 三 kind 退出 0。两轮独立复审均 APPROVED。Windows 私有控制台脚本（本机无 pwsh，用注释标注的 powershell.exe 适配副本）复跑 git/pytest/安装入口均 exit 0；自有临时根已清，大型构建树迁出至 `C:/Temp/s6a/_sid-g07-retired` 供人工删。证据与交接：[`sid-g07/handoff.md`](../s6-p3-09-sid/review/p3-r09/sid-g07/handoff.md)。经总控补强和独立复验后并入 `v2-clean-rewrite@d7fa4b13a1094bb11c7135b1faa77d8594d87226`。最终源码 `46d088aa311b322f3571b78580be57737d909a54` 和精确 CI 见[发布验收](../s6-p3-09-sid/review/p3-r09/sid-g07/root-acceptance.md)。
