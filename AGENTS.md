# ProofMesh-Orchestrator 工程守则 (AGENTS.md)

本仓库作为 `ProofMesh` 主站（`pm-host` / `pm-service`）与 `ProofMesh-Edge-Verifier`（`pmev-server` / `pmev-shadow`）之间的**独立编排、大图编译、草稿桩级联失效与 M7 生产切流实验模块**。

## 五大铁律

1. **零凭据与敏感信息入库**：
   - 严禁在源码、测试、配置示例、日志或回执摘要中出现真实 `pmt_*` PAT、`PM_VERIFY_*` 令牌/HMAC 私钥、R2/S3 密钥、SSH 私钥或未公开服务器公网 IP。
   - 所有对外导出与状态打印必须自动脱敏 `pmt_[A-Za-z0-9_-]+` 为 `pmt_[REDACTED]`。
2. **草稿桩（`sorry`）与正式账本物理隔离**：
   - 允许下游基于带 `sorry` 的待证接口桩提前并行验证（`lean4:l1-draft`），但草稿桩状态必须存储在独立的 `draft_stubs.sqlite3`，与正式核验索引库 `formal_ledger.sqlite3` 物理隔离。
   - 草稿结果绝不带签名、绝不进入正式包索引、绝不计入正式数学合入完成度。
3. **双态通讯同构（SSH 隧道实验态 ↔ 同机闭环生产态）**：
   - 业务域模块（`graph`、`cascade`、`cutover`、`ceremony`）只能依赖 `TransportSession` / `PmHostClient` 抽象，严禁硬编码 SSH 命令或公网网关地址。
   - 实验期通过 `mode = "ssh_tunnel"` 动态建立本地回环端口转发直达目标机 `127.0.0.1` 内部端口；大规模上线期切换 `mode = "colocated"` 直连同机回环 HTTP 并暴露本机 Unix Domain Socket（`/run/proofmesh/orchestrator.sock`），业务代码零改动。
4. **上游协议与流量治理合规**：
   - 请求 `pm-host` 强制携带 `Accept-Encoding: gzip` 并**显式省略 `Cookie` 与 `Origin` 头**（兼容 `same_origin` 免 CSRF 路径）。
   - 优先使用 `traffic.rs` 免计费写/轮询接口（`manage_task`、`replan_node`、`update_node`、`list_work(view="open_nodes")`）；调用计费读接口必须支持 `If-None-Match`（`304` 零字节消耗）与 HTTP `429 Retry-After` 指数抖动退避。
   - 非幂等或提交状态不确定的 `POST` 在连接中途断开时**严禁自动盲重放**，必须先做只读幂等对账。
5. **外部 SQLite 只读零钉锁**：
   - 读取 `pmev-shadow` 的 `shadow.db` 或 `pmev-server` 的 `pmev.sqlite3` 时，必须使用 `file:<path>?mode=ro` URI 且在单次短查询内立即关闭连接，严禁长事务钉住 WAL frame 0。
