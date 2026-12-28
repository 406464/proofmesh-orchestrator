# ProofMesh-Orchestrator (`pm-orch`)

**PM 原生社区接力**　[四仓联调与验收](docs/NATIVE_RELAY.md) · [路线图](docs/ROADMAP.md) · [首轮试点说明](docs/RELAY_TRIAL.md)。站长只发布根题，参与者在 PM 题目页或 MCP 内拆题、交接和提交。下面的本地教程可单独使用。

**Edge Lab 成员协作版**　[快速开始](00-先读我.md) · [可选归还名额实测](docs/QUOTA_1377.md) · [新回放](03-名额回放.html)。默认等待。正式回执、计分与根合入仍待验收。下文包括工程目标，运行范围见本轮记录。

独立的 Python 3.11+ 零外部依赖编排模块，用于在不侵入修改 `ProofMesh` 主站与 `ProofMesh-Edge-Verifier` 核心协议的前提下，解决大规模形式化数学协作（如 StrongBSD）与生产切流的三大核心卡点：

1. **卡点 03（单根发布、`depends_on <= 32` / `children <= 8` 上限与 429 零丢边导入）**：`proofmesh_orchestrator.graph`
   - 将任意高扇出（`>8`）与高扇入（`>32`）的逻辑定理 DAG 自动编译为符合 `pm-service` 硬约束的平衡 8 叉领域树 + 二级合取聚合树（单级无损表达 `32² = 1,024` 依赖，自动生成机械 Lean `And.intro`/投影胶水证明，零真实依赖截断）。
   - 本地 SQLite WAL 保存**无截断全量索引**（突破 `mcp/jobs.rs` `32/128` 展示上限）与 `(root_version, subgoal_id, content_sha256)` 贡献去重账本。
2. **卡点 11（378 层深依赖 `sorry` 桩并行开工与逆向传递闭包级联失效）**：`proofmesh_orchestrator.cascade`
   - **模式 A（蕴含步脱耦降维）**：将深串行链 `H_0 → H_1 → … → H_N` 编译为 `depends_on=[]` 的独立蕴含叶节点 `S_k : H_{k-1} → H_k` + `log_8(N)` 复合胶水树，首秒全层 `OPEN` 可并行认领与 `lean4:l1` 正式验证。
   - **模式 B（物理隔离草稿桩 + 逆向级联失效）**：独立 `draft_stubs.sqlite3` 管理待证接口桩与 `lean4:l1-draft` 预检；当上游接口修订时，自动计算逆向传递闭包 $\text{Desc}(U)$，按 `<=50` 分批冻结排空在途租约，并定位最小公共祖先（LCA）用 `keep_children` 保留未受影响独立分支、原子重基受影响子图。
3. **生产切流门禁（M7 72h 影子双跑审计、D12 零 404 排空切流与离线多签仪式）**：`proofmesh_orchestrator.cutover` & `ceremony`
   - 按独立观察窗口只读审计专用 `shadow.db`，同时核对 Host 逐通道计数和连续 72 小时证据（强制 `divergence == 0 && lost == 0`，分离同机 `plan_unavailable` 竞态与候选故障，检查 `pending_notices` 防误降权历史成员），自动化执行 D12 旧队列归零排空检查与不相交双密钥集离线多签编排。

---

## 双态通讯架构（实验期 SSH 隧道 ↔ 上线期同机内部闭环）

上层逻辑完全面向 `TransportSession` 编程，通过配置一键切换：

- **实验期（`mode = "ssh_tunnel"`）**：托管系统 `ssh -N -L`（临时空配置，自动规避脏 `/dev/null`）将远端 `pm-host`（`127.0.0.1:8788`）、旧验证器（`:8791`）、`pmev-shadow`（`:8781`）映射到本地随机回环端口，通过本机回环访问。
- **大规模上线期（`mode = "colocated"`）**：与主站同机部署，下行直连本机 `127.0.0.1:8788` / `:8791` Keep-Alive 池，上行通过本机 Unix Domain Socket（`/run/proofmesh/orchestrator.sock`, `0660`）提供微秒级内部闭环 RPC。

---

## 本地研究台

在仓库根目录运行 `python -B -m proofmesh_orchestrator.bench --open`，或在 Windows 双击 `start-edge-lab.cmd`。参阅[试验田操作与验收说明](docs/LOCAL_EDGE_LAB.md)。使用本机 Lean 编译固定样例，默认仅监听回环地址。

## 快速开始

```bash
# 运行全部单元测试（仅需 Python 3.11+ 标准库，或使用 pytest）
python3 -m unittest discover -s tests -v

# 1. 编译高扇入/高扇出逻辑 DAG 为符合 PM <=8 子节点 / <=32 依赖的计划
python3 -m proofmesh_orchestrator.cli compile-dag --demo-fanin 70 --out /tmp/plan.json

# 2. 将深层依赖链降维为全并行蕴含步 + 计算局部接口变更的级联失效范围
python3 -m proofmesh_orchestrator.cli analyze-cascade --demo-consecutive --changed pairStep --change-kind proof_only
python3 -m proofmesh_orchestrator.cli analyze-cascade --demo-consecutive --changed pairStep --change-kind statement_changed

# 3. 审计 pmev-shadow 的 shadow.db 72h 窗口门禁与 D12 排空状态
python3 -m proofmesh_orchestrator.cli audit-shadow --shadow-db /path/to/shadow.db --window-hours 72 --min-compared 3000 --evidence /path/to/observation.json
python3 -m proofmesh_orchestrator.cli check-drain --shadow-db /path/to/shadow.db --stats /path/to/outgoing.json
```

详见 [docs/ROADMAP.md](docs/ROADMAP.md) 与 [docs/PM_HOST_INTEGRATION.md](docs/PM_HOST_INTEGRATION.md)。
