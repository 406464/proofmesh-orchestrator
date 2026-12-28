# 实施路线图 (ROADMAP.md)

## 总体演进节奏

| 里程碑 | 周期 | 核心交付物 | 验收门禁（Definition of Done） |
| --- | --- | --- | --- |
| **M1 · 双态通讯底座与卡点 03 大图编译器** | Day 1–2 | `transport/`（SSH 隧道 + 同机 Loopback/UDS + gzip/ETag/429 退避连接池）、`store.py` 双库隔离账本、`graph/compiler.py`（`>8` 扇出平衡树 + `>32` 扇入合取树 + Lean 胶水生成） | 离线单测全绿：64~100 扇入自动折叠为 `<=32` 二级合取节点且零丢边；50+ 扇出编译为深度 `<=2` 的 8 叉汇总树；`429 Retry-After` 退避与幂等断点续传零重复建点 |
| **M2 · 378 层并行桩与逆向级联失效引擎** | Day 3–5 | `cascade/engine.py`（378 层蕴含步脱耦降维、`draft_stubs.sqlite3` 隔离预跑池、波前自动晋升器、逆向传递闭包冻结与 LCA `keep_children` 局部重基） | 378 层链降维后全叶节点 `depends_on=[]` 首秒可并行认领；修改 `pairStep` 证明体仅重验受影响闭包、`tripleStep` 原回执复用；修改接口签名精确冻结下游并计算最小 LCA 重基集；草稿库与正式库 0 交叉污染 |
| **M3 · M7 72h 影子审计器、D12 排空器与离线多签** | Week 2 | `cutover/shadow_auditor.py`（72h 滑窗审计、`plan_unavailable` 分离、`pending_notices` 安全门禁、D12 旧队列排空器）、`ceremony/trust_root.py`（不相交双密钥集会签编排） | 对接西邮 `shadow.db` 实测：任一 `divergence > 0`、`lost > 0` 或未清空 `pending_notices` 均精准阻断切流；更新根密钥与包签名密钥重叠时 100% 拒绝生成会签包 |
| **M4 · 同机内部闭环守护进程与首批 BSD 子图联调** | Week 3+ | `pm-orch daemon` 同机 UDS 守护服务、经 SSH 隧道在测试站完成“连续三数”及首批 8–16 个真实 BSD 模块的站内单根拆题→多人认领→局部失效→终审闭环 | 从 `mode="ssh_tunnel"` 切到 `mode="colocated"` 业务层零代码改动；站内完成 `R06–R10` 与 `R22/R26` 联调签收 |
