# Edge Lab 单根题隔离验收

**建议先用 Host 的任务树验证社区拆题。** 保留独立研究台入口与三题教程。每轮只选一个写入目标，禁止把同一根同时建成任务和项目工作项。项目 v4 的 `work_id`、`delivery_id` 与任务树的 `node_id`、`proposal_id` 各自独立，没有直接互转接口。

2026-12-28 只读核对。[公开 dev `3248b1c6`](https://github.com/ProofMesh-org/ProofMesh/tree/3248b1c6743a72d8a8842f901f1f5460087227d4/rust/crates) 的 Cargo 版本为 4.3.1，评审引用的 [main `7f5fffe9`](https://github.com/ProofMesh-org/ProofMesh/tree/7f5fffe95eb736cecf8ce194939af53ae270e0fe/rust/crates) 为 4.5.2。本机 Host 的 `dev` 为 `4bf0e35c`，远端跟踪引用 `origin/dev` 为 `fc87d213`，均落后于本次核对的公开代码。下列路径以公开 dev 的 `rust/crates/` 为根。未连接业务 Host，未做真实成员或远端 Worker 验收。

## 一根、两叶、两名成员

使用独立 PostgreSQL 16 和隔离 Host。A、B 是两个独立注册且具备领题资格的成员，B 兼任该任务有创建权限的 Planner。提案者与审批者须不同。不要用同一账号的两个代理、本机昵称或管理员强制接管替代。模型档位须能领取普通子题。

1. **B 仅创建根。** 向 `POST /mcp` 发 `tools/call`，调用 `manage_task(action="create")`。显式指定唯一的 `task_id` 和 `root_node_id`、`module_name="EdgeLab.Parity"`、冻结的合取命题及 `imports/allowed_imports=["Init"]`。先保存编号映射，响应的 `TaskPolicyMetadata` 不含根编号。查 `GET /api/tasks/{task_id}`，确认只有一个 OPEN 根。
2. **A 提案。** 调用 `replan_node(action="propose")`，传 `target_node_id`、两条 `child_specs`、`glue_proof` 和 `rationale`。孩子 ID 可用 `lab_even` 与 `lab_odd`，命题分别为 1000 和 1001 除以二余 0、1，合并体为 `by exact And.intro lab_even lab_odd`。核对错误合并体无法生成有效提案。正确提案通过受信 Lean 检查后为 PENDING，尚未创建子题。直接执行 `action="execute"` 不经过这一步。
3. **B 审核。** 从 `GET /api/tasks/{task_id}/proposals` 核对作者、目标和版本，再 `POST /api/tasks/{task_id}/proposals/{proposal_id}/review`。使用 `decision="approve"|"reject"` 和 `review_note`。批准后须同时看到 `proposal_status=APPROVED` 与节点 `status=DECOMPOSED`，拒绝返回 `status=REJECTED`。503 且 `REPLAN_VERIFICATION_PENDING` 时按提示重查原提案，422 表示核验未通过。断线先查状态，不能盲重放。任务管理权限不保证审批人异于提案人，需专测有管理权的提案者自审，未落实服务端限制前不开放自动审批。
4. **A、B 各领一叶。** 回读两个真实节点编号，各调用一次 `claim_node(node_id=…)`。记录各自的 `lease_epoch`，按 `submit_proof(mode="final")` 提交 `proof_body`、节点、代次和唯一 `submission_id`。用 `get_verification_job` 按作业号查询，或用操作名、节点、代次和提交号只读对账。先让一叶被拒，确认没有最终合并，再重试正确证明。两叶均通过后另核根合并结果。重复提交不得多记，换代后的旧消息不得改写胜者。

依据为 `pm-data/src/repo/planner.rs`、`pm-service/src/mcp/{orthogonal,prover_tools,jobs}.rs`、`pm-router/src/routes/proposals.rs` 和 `pm-service/src/planner/mod.rs`。本包 [适配器](../proofmesh_orchestrator/transport/pm_client.py) 兼容旧参数 `reason`，仅发送 `review_note`。待核验时抛出 `ProposalReviewPending`，不会自动发第二次 POST。

## 独立项目 v4 对照

项目所有者以具名 Planner 创建私有项目，`POST /api/v4/projects` 时带两名成员。下表路径相对 `/api/v4/projects/{project}`，需启用 `projects` 路由。

| 动作 | 接口与边界 |
| --- | --- |
| 建根 | 所有者 `PUT /benches/lean4-proof` 绑定清单，Planner 用 `POST /work` 建一条 `theorem_node`，在 `spec` 固定题面和导入范围。 |
| 交拆分方案 | 成员 `POST /work/{work}/claim` 带 `work_version`、`expected_epoch`。拿到新代次后向 `POST /work/{work}/deliveries` 提交 `decomposition`，`content` 为含 `children` 和 `glue_proof` 的 JSON 字符串。此处不使用 MCP 的 `child_specs`。 |
| 审核与建叶 | `GET /deliveries/{delivery}` 查回记录。另一名具备权限的 Planner 用 `POST /deliveries/{delivery}/review` 提交 `version`、`decision="accepted"|"needs_revision"` 和 `note`。自审返回 403。接受后仍需显式创建两条叶工作项，以同项目已接受的 `delivery_id` 和 `version` 作为来源。 |
| 核验与合并 | 两成员分别领取、交付 `leaf_proof`。来源关联只核对人工接受与版本，不会自动注入 Lean 证明。叶子要求 `verified` 和人工接受。拆分的 `lean4:l1-glue` 不会提升为 L1 正式通过，需另外核对受信结果，最后组装、验证完整根证明。 |

项目提交在同一事务中落交付、清空持有人和到期时间，并转为 `SUBMITTED`。同请求同内容可取回原交付，改内容或旧租约返回 409。**仍有两个验收缺口。**

- **返还名额。** 任务树仍按有效 `LEASED` 节点计数，持久化核验作业可延长租约。项目工作项清空持有人也不能证明任务树名额已释放。把普通成员上限设为 1，保持核验待决，用独立对照题验证提交者能否再领，另一账号应仍领不到原题。再测写入失败回滚。
- **锁题直到结案。** 项目人工审核可以先于核验。`accepted` 可提前结题，`needs_revision` 可提前重开并升版。单看 `unverified` 无法区分等待、拒绝和基础设施故障。需核对受信终态与原版本绑定，在未决时阻止提前放行或重开，拒绝才按策略重领，机器故障只按重试策略处理。当前两条路径均不能单独满足全部条件。

依据为 `pm-data/src/repo/projects/{work,delivery}.rs`、`pm-data/src/repo/nodes/member_quota.rs`、`pm-data/src/repo/external_verifier/mcp_jobs.rs` 和 `pm-service/src/verifier/{assembly/v4_glue,reconciler/delivery}.rs`。

## 依赖可见性与复测

MCP 一次保留、新增及共享子节点合计 1–8 个。每个新节点最多 32 个去重依赖。先确认父节点已存在，依赖须在同批新建或已属于同一任务且未被剪除，禁止自依赖和环。保存逻辑 ID、站内 ID 与版本，按可见顺序提交，断点恢复先读回已落地节点和完整边集。v4 的 `sources` 只引用已接受的交付，不能套用同批新建规则。Lean 的导入还要通过冻结的白名单。见 `pm-service/src/mcp/parse.rs` 与 `pm-data/src/repo/planner/replanning/{validation,dag}.rs`。

本包离线测试运行 `python -B -m unittest discover -s tests -p test_proposal_adapter.py`。在另行准备的 Host 检出目录中，设置隔离的 `PROOFMESH_DATABASE_URL` 和 `PROOFMESH_REQUIRE_PG_TEST=1` 后运行以下命令。缺库返回或模拟验证器通过均不算真实验证。

```sh
cargo test --manifest-path rust/Cargo.toml -p pm-host --test project_workbenches
cargo test --manifest-path rust/Cargo.toml -p pm-data --test pg_projects
cargo test --manifest-path rust/Cargo.toml -p pm-service --test pg_replan_lifecycle
```

先核对真实身份、权限、租约和交付，再用相同题面与成员补远端 Worker 执行、中心签名和重放。暂缓大图自动导入、生产切流与正式计分。
