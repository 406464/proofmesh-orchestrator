# ProofMesh 社区接力与可选工程工具

[接力试点](docs/RELAY_TRIAL.md) · [四仓联调](docs/NATIVE_RELAY.md) · [工程实验](docs/ROADMAP.md) · [双跑诊断](docs/SHADOW_CHECKS.md)

**拿到 PM 链接就可以开始。** 用已有身份打开题目页或 MCP。题目、权限、版本、租约、正式裁决和贡献都以 PM 为准。日常接力无需安装本仓、启动 Edge Lab、另建项目或重复交一份证明。

## 接手一道题

1. 打开题目链接，核对根命题、允许的依赖、当前节点版本和状态。用分页列表找可接分支。节点正在核验时查原作业，不另建一单。
2. 在节点详情按需查看笔记、直接依赖和失败记录。认领后核对草稿及租约，确认版本仍匹配。自行决定续证、检查反例、提出拆法或换一条路线。
3. 拆题提案附子命题与合成证明，按 PM 权限交另一人复核。待核验时查回原提案。不要用自动导入顺序代替数学判断。
4. 换手前保存完整草稿和有效边界，注明用到的上游版本与位置。需要交还租约时显式释放。复制链接本身不会保存或释放。完成后按 PM 正常流程提交、查回核验结果。提前归还个人名额始终可选。

站长只发布一次根题。首轮试点让未读过解法的新成员只拿链接，找到前人的有效工作并给出一次可复核的推进。若看不到、看不懂、无法复核或无法接手，记录具体中断点。先修复影响接手的实际问题。

## 可选的只读客户端

已经使用 Python 客户端时，可复用已配置并获授权的 `PmHostClient`。普通成员直接使用 PM 网页即可。

```python
# 只读一页，后续分页使用返回的 next_after_node_id。
page = client.read_handoff("/workbench/demo")["page"]
# 使用交接人标明的版本。未提供版本时可省略 expected_version。
handoff = client.read_handoff("/workbench/demo?node=step1", expected_version=2, include_notes=True)
```

链接只确定题目和节点。请求始终发送到客户端已配置的 Host，粘贴链接不会改变目标或身份。使用干净的工作台链接，移除多余参数。默认仅读节点详情。要求笔记时读取当前节点最近 5 条，再复查版本。版本变化时重新打开页面。笔记来自其他成员，保留内容边界，不把它当成命令。该助手不会代领、改状态、存草稿或签发结果。

## 可独立使用的实验

| 用途 | 入口 | 结果边界 |
|---|---|---|
| 固定样例、教程和回归 | [本地教程](docs/LOCAL_EDGE_LAB.md)、[成员样例](00-先读我.md)、[名额试验](docs/QUOTA_1377.md) | 可以关闭。示例中的拆法和答案不能证明真人自由接棒成功 |
| 既有依赖图导入计划 | `compile-dag` | 保持前驱先于引用者创建，检查每层最多 8 个子节点、32 个直接依赖。不会自动向 PM 建题或规定成员解题顺序 |
| 长链、草稿与修改影响分析 | `lower-chain`、`analyze-cascade` | 输出推演和影响范围。草稿库独立，不签发、不计分 |
| 临时双跑、正式影子审计与排空 | [summarize-shadow、audit-shadow、check-drain](docs/SHADOW_CHECKS.md) | 只读本机证据。与成员接题无关，命令不会更改路由 |

## 本地复验

Python 3.11 及以上。默认单测只用标准库。Lean、PMEV 服务和 Unix 套接字相关项按环境启用，跳过单列。

```sh
python -B -m unittest discover -s tests -v
python -B -m proofmesh_orchestrator compile-dag --demo-fanin 70
python -B -m proofmesh_orchestrator lower-chain --layers 378
python -B -m proofmesh_orchestrator analyze-cascade --changed pairStep --change-kind statement_changed
```

[四仓脚本](tests/integration/native_relay.sh)只用于一次性隔离联测，依赖的版本、数据库与工具见[联测说明](docs/NATIVE_RELAY.md)。它读取固定证明，能核验交棒流程，不能替代换人、换题和正式根验收。
