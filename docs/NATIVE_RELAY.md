# PM 单根社区接力联调记录

2026-12-29，隔离环境。题主只创建一次根题，社区角色完成两层拆分、独立复核、交棒和提交。两片叶子均为 `VERIFIED`，根题为 `PREFLIGHT_PASSED`。这是固定样例的工程验收。真人自由解题、正式合入和贡献结算仍待验。

**参与者从 [PM 试点说明](RELAY_TRIAL.md) 开始。** 打开 PM 工作台，选中节点，展开“交接节点”。复制接手信息只带节点链接、版本、状态和直接依赖。成员按需读取当前节点最近 5 条笔记。要补充进度，在“笔记与公告”关联节点，再填写交接模板。复制链接、写笔记、保存草稿和释放租约是四个独立动作。

## 配套版本

| 仓库 | 检出版本 | 本轮责任 |
| --- | --- | --- |
| [ProofMesh](https://github.com/ProofMesh-org/ProofMesh/commit/c3c0f43922e84039654faa08ccb31bb654aab9b1) | `c3c0f43922` | Host 管理题、权限、租约和结果。在调度复核前和数据库事务内检查提案人，具名成员换会话或获得管理员权限后仍不能自批或自驳。保留旧的无成员身份 Host 管理入口 |
| [proofmesh-web](https://github.com/ProofMesh-org/proofmesh-web/commit/59d34404e363335d1811af64a9d6b6cb8baa17cc) | `59d34404e3` | 复用工作台节点详情、笔记和提案页。过滤额外 URL 参数，不复制草稿。本人提案显示独立复核提示 |
| [ProofMesh-Edge-Verifier](https://github.com/ProofMesh-org/ProofMesh-Edge-Verifier/commit/62783aa0b25bae251ea4aee6961c00bb5c68bf90) | `62783aa0b2` | 只增加可选集成测试，沿用现有 Host 接口、服务端和 worker。无生产协议或二进制行为变更 |
| [proofmesh-orchestrator](../tests/integration/native_relay.py) | 本文所在提交 | 成员客户端和一次性测试驱动。无常驻调度、第二套任务表或独立裁决 |

前三仓分支为 `feat/native-community-relay`，本仓分支为 `feat/edge-lab`。集成或复测时优先使用表里的提交。先部署 Host 权限校验，再部署 Web。原页面和旧客户端可以继续工作。仅为这项功能无需升级生产 PMEV，亦无需在站上常驻 Edge Lab。

## 在隔离机复现

使用 Linux 非 root 账号和可用的 systemd 用户会话，按 PMEV 的要求开放用户级 cgroup 委派。需有 Rust/Cargo、Node 22 和 npm、Python 3.11+、PostgreSQL 16 及 `postgresql-common` 的 `pg_virtualenv`。准备包含 `bin/lean`、`bin/lake` 的 Lean 4.36.0 私有工具链副本。保证构建依赖可下载或已有缓存。首次在干净的 Web 检出内运行 `npm ci`。不需要站点令牌、线上数据库或 R2 配置。

四个目录并排放置，在本仓根目录执行下列命令。按本机位置调整工具链目录。

```bash
PMEV_TEST_LEAN="$HOME/lean-4.36.0-private" \
  bash tests/integration/native_relay.sh \
    ../ProofMesh ../proofmesh-web ../ProofMesh-Edge-Verifier
```

[脚本](../tests/integration/native_relay.sh) 先构建 Web 并运行工作台测试，随后构建 Host、官方 Lean 工具和 PMEV，运行成员适配测试及 `pm_host_native_relay`。程序检查实际执行的测试数和根状态，过滤器未命中也会报错。默认把 Cargo 产物放在验证器仓库的 `target/native-relay`，可用 `CARGO_TARGET_DIR` 指定缓存目录。PostgreSQL 临时集群随测试退出回收。

## 验收路径

1. 测试启动实际 Host、PMEV server 及同机两个不同身份的 worker。使用临时测试账号、`relay-test` 测试档位、官方 `kproof-export` 和 `kproof-replay`。题面与证明来自 PMEV 仓的 [Consecutive.lean](https://github.com/ProofMesh-org/ProofMesh-Edge-Verifier/blob/62783aa0b25bae251ea4aee6961c00bb5c68bf90/deploy/pilot/consecutive/Consecutive.lean)。
2. Owner 建题时指定 Ada、Bea 为协管。Ada 提议把 `sixDividesThreeConsecutive` 拆为 `pairEven`、`tripleStep`，接着将 `pairEven` 继续拆为 `pairStep`。两次自审都返回 403，Bea 分别复核。审批待核验时回读原提案，遵循服务端提示再次审批。
3. 故意向 `tripleStep` 提交错误证明，收到可信拒绝，实测节点恢复为 `OPEN`。Ada 在 `pairStep` 写节点笔记，使用 `save_checkpoint` 保存草稿和说明并显式释放租约。
4. 普通解题成员 Cy 通过 `list_work(view="open_nodes", limit=1)` 读两页，核对 `next_after_node_id`、节点版本和草稿标志。读取 `GET /api/tasks/{task_id}/notes?node_id={node_id}&limit=5` 和节点详情，接手后核对草稿代码与说明。Ada 的旧租约提交被拒，Cy 的租约保持有效。
5. Cy 续写 `pairStep`，Ada 重新领取并完成 `tripleStep`。逐个核对可信作业、节点状态与提交号查回的作业号。仅当根题回读到 `PREFLIGHT_PASSED` 才结束。

```text
relay after rejection OPEN
relay note and two work pages recovered
relay old lease refused, checkpoint retained
relay leaf pairStep VERIFIED
relay leaf tripleStep VERIFIED
relay root PREFLIGHT_PASSED
```

## 其他实测和边界

- 独立 Edge 浏览器检查使用构建后的 Web 静态资源和临时 Host 的真实 API。以 Cy 身份打开带额外参数的 `/workbench/relay_test?node=pairStep`，确认剪贴板中只有干净的节点链接和接手信息。点击查看后才请求节点笔记，返回 200 并显示前任内容。此项在上述脚本之外执行。
- 全仓默认用例分开运行。Host Rust 898 通过、12 忽略，Host Python 410 通过。Web 页面 628、API 75 通过。PMEV Rust 1,197 通过、63 忽略。编排器 Python 90 通过。另行运行 PMEV 官方工具链、缺父节点复核和本次单根联调用例。默认忽略的其他场景没有统一放开。
- 该样例在单机 WSL 中运行，未做跨物理机接管、`sieve` 审计、BSD 模块搬运或生产流量切换。未通过真人盲测前，不能由此推断陌生人一定能独立接棒。后续按[路线图](ROADMAP.md)用新题、不同人员复测。
