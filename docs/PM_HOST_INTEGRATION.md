# 与主仓 `ProofMesh`（`pm-host`）及 `PMEV` 的联调契约

本文档基于 `ProofMesh`（`v4.5.2`）与 `ProofMesh-Edge-Verifier`（`v0.4.0`）源码梳理两边接口边界。

---

## 一、第一阶段：主仓 `ProofMesh` 零代码修改直连契约（实验期立即可用）

### 1. 端口与传输规范
- **目标内网端口**：
  - `pm-host`：`127.0.0.1:8788`（`PROOFMESH_RUST_BIND`）
  - 旧 `pm-verifier-server` / `pmev-shadow`：`127.0.0.1:8791` / `:8781`
  - 本机原型的 PMEV 自检使用独立的回环服务和临时端口，详见 [LOCAL_EDGE_LAB.md](LOCAL_EDGE_LAB.md)。
- **HTTP 头强制约定**：
  - 必须携带 `Authorization: Bearer <token>` 与 `Accept-Encoding: gzip`；
  - **严禁携带 `Cookie` 或 `Origin` 头**（使 `pm-router/src/routes/github.rs` 的 `same_origin` 检查无条件放行 API 调用）。

### 2. `pm-host` 关键接口与硬上限映射

| 动作 | 调用的 `pm-host` 接口 | 主仓硬限制（源码位置） | 本模块适配策略 |
| --- | --- | --- | --- |
| 创建唯一根题 | `POST /mcp` → `manage_task(action="create")` | 仅允许单根节点，`module_name` 须含 `.`（`A.B`），禁带 `child_specs`（`planner/mod.rs:297`） | 可预先保存并显式传入 `task_id`、`root_node_id` 与导入列表。创建响应 `TaskPolicyMetadata` 没有根编号，若未指定须另行只读查回。见[单根试点](ROOT_PILOT.md) |
| 展开拆题树 | `POST /mcp` → `replan_node(action="execute")` | 每次总子节点 `1..=8`，单节点 `replan_count < 5`（`replanning.rs:94`），每个 `child_spec.depends_on <= 32`（`child_specs.rs:76`） | 编译为 8 叉领域树（每节点仅 replan 1 次）+ 二级 32 扇入合取聚合节点（支持 `32²=1,024` 依赖） |
| 审批社区拆题提案 | `POST /api/tasks/{task_id}/proposals/{proposal_id}/review` | `DEC-33`（`mcp/dispatch.rs:141`）在 MCP 层关闭了 `approve_replan_proposal` | 审批动作统一走该 REST 接口，或由授权 Planner 直调 `replan_node(action="execute")` |
| 批量冻结并释放受影响后继 | `POST /mcp` → `update_node(action="dispatch", paused=true, force_release=true)` | 单次 `node_ids` 上限 `1..=50`（`planner/mod.rs:405`） | `cascade` 引擎自动按 50 个节点分块批量冻结排空 |
| 高频状态轮询 | `POST /mcp` → `list_work(view="open_nodes")` / `get_verification_job` | 在 `traffic.rs:49-85` 中 **`Cost = None`（完全免限流）** | 编排主循环只用免计费接口；低频调 `GET /api/tasks/{id}`（Cost 8）必带 `If-None-Match` 与 `Retry-After` 退避 |
| 验证引用检索 | 本地 `formal_ledger.sqlite3` | `mcp/jobs.rs:33` 软截断为每行 `32`、每任务 `128` 个 `vj_*` | 本模块在提交/对账时实时落盘 100% 完整映射，不依赖 Host 文本扫描返回 |

---

## 二、第二阶段：大规模上线时建议向主仓 `ProofMesh` 提的 4 个微演进钩子

当实验验证通过、准备合入全量 1.5 万模块 StrongBSD 时，只需在主仓提 4 个向后兼容的小 PR：

1. **配置切换消除同机 `plan_unavailable` 影子未比对项（主仓 0 代码改动，仅改部署 env）**：
   - 在主站排空后移除 `PM_VERIFY_PLANS`，使 `HttpExternalVerifier` 自动切到纯数据 `POST /v1/enqueue-lean`，避免旧验证器秒结删除计划文件导致 `pmev-shadow` 记 `plan_unavailable`。
2. **`merge.rs` 大课题模块化终审快车道（约 50 行 opt-in 分支）**：
   - 当前 `pm-service/src/verifier/assembly/merge.rs:165` 将整题拼成 `<= 2 MiB` 单文件。增加特性开关：当总源码 `> 2 MiB` 且验证器开启 `lean4:dag-l2` 时，直接按节点模块清单调用 `POST /v1/enqueue-dag`。
3. **原生逆向 `depends_on` 置脏标记 `STALE_UPSTREAM`**：
   - 在 `pm-data/src/repo/planner/replanning/dag.rs` 为 `replan_node` 增加 `cascade_invalidate_dependents: bool` 选项，允许原子重写被外部依赖的节点并将其传递后继置为待重验，无需提升到 LCA 整块重排。
4. **可选同机 Unix Domain Socket 监听**：
   - 当本编排器与 `pm-host` 同机闭环运行时，除 `127.0.0.1:8788` Keep-Alive 池外，可在 `pm-host/src/main.rs` 选加 `PROOFMESH_RUST_UNIX_SOCKET=/run/proofmesh/host.sock` 以进一步压低同机 IPC 延迟。
