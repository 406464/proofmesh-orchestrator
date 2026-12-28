# 成员协作试点记录

**本轮达到 Host 的 `PREFLIGHT_PASSED`。** 两个账户独立鉴权，两道叶子为 `VERIFIED`。站内根节点仍显示 `DECOMPOSED`，任务尚未正式 `MERGED`。本轮只验收固定的两道余数题和它们的合取，不收任意代码。

## 复现环境

2026-12-28，Windows x64，Python 3.14，PostgreSQL 16.16，隔离构建的 [pm-host 4.3.1](https://github.com/ProofMesh-org/ProofMesh/tree/3248b1c6743a72d8a8842f901f1f5460087227d4)，Lean 4.36.0。两名成员均为隔离环境内的临时账号。使用受限的回环测试接头，仅允许预置题型的 Lean 模板，临时测试签名只在本轮隔离环境使用。生产账号、远程 Worker、正式回执与真实计分均未接入。

| 复核项 | 观察 |
| --- | --- |
| 仅建根题 | 规划员 B 创建一个任务，仅有一个 OPEN 根。A 提案后仍没有子题。 |
| 审批权限 | 用成员 A 身份直接请求审批，Host 返回 403。页面也禁止发起人自审。B 具备审批权限，首次审批遇到 503 待核验时没有创建子题。刷新、确认原提案后由 B 再次审批，根题转为 DECOMPOSED。未测具备双重权限的提案人在 Host 直接自审。 |
| 错证重领 | A 提交错误证明后，Host 返回 COMPILE_ERROR 和 PROOF_REJECTED。原叶仍为 LEASED，另一叶未完成，根题未预检通过。A 显式释放，不改变原检查点，重领时租约由 1 变为 2。 |
| 完整证明 | A、B 的两道叶子分别通过，编排器根据实际节点编号生成合并证明。Host 预检通过。两个浏览器流程均通过，本地接头共记录 12 次 Lean 调用，包括两次预期拒证。 |
| 提交名额 | 上限设为 1。核验待决期间，B 不能抢占原叶，A 对另一任务的开放叶发起领取也被拒绝，错误为 LEASE_LIMIT_REACHED。核验结束后，A 可领取原先的对照叶。两轮结果相同。 |
| 断线与重放 | 客户端在提交前持久化提交号和代次。未得到确认时仅查询旧提交号，再查绑定作业。单测覆盖断线重启、过期与旧代次、非本人租约、错题和重复审批。完整的跨机接管与生产迟到投递仍待测。 |

名额行为来自 [Host 的有效租约计数](https://github.com/ProofMesh-org/ProofMesh/blob/3248b1c6743a72d8a8842f901f1f5460087227d4/rust/crates/pm-data/src/repo/nodes/member_quota.rs)。若要在持久化接收时返还名额，需要协调站内成员配额、单实例占位、核验失败后原租约的归属及并发事务。此版本不主动释放待决题，也不改 Host。提前释放会让其他人可能在核验结束前抢题。

## 在自己的隔离 Host 上操作

1. 准备同版本隔离 Host、独立 PG、仅供该实例的可信核验服务，以及两个不同成员。B 为有创建和审批权限的规划员，A 为有普通题领取资格的成员。两个进程均须能访问本机回环端口。只允许对独立测试环境操作。
2. 每位成员单独从受控环境向自己的进程提供 `EDGE_LAB_MEMBER_TOKEN`。不要把值写入命令、网页、配置样例或版本库。示例中的 8788 为本机隔离 Host 端口，模型名须替换为该 Host 已登记的实际名称。A 与 B 不共用令牌。运行目录须为解压后的项目根。
3. B 运行以下命令，仅在首次建题时省略任务编号。点击“仅创建根题”后将页面的任务编号交给 A。

```sh
python -B -m proofmesh_orchestrator.member --host-port 8788 --model-id MODEL
```

4. A 运行下列命令。把示例任务编号换为 B 创建的编号。B 也可用同样参数重新打开原任务。

```sh
python -B -m proofmesh_orchestrator.member --host-port 8788 --model-id MODEL --task lab_0123456789ab
```

5. A 提案，B 刷新后手动确认审批。若收到核验待决，请查原作业，确认通过后再提交原方案或确认原审批。A 领偶数题，B 领奇数题。可让 A 先交错误示例，查询结论，明确被拒后释放，再重新领取。有冷却期时须等待 Host 允许领取。核验中只查询原作业。两叶通过后刷新至根题预检。
6. 页面会清除启动地址的片段。平时用页面内的“刷新状态”，整页重载后可在终端按回车重新打开。退出用 Ctrl+C。每个成员的作业索引存在用户目录的 `.proofmesh-edge-lab/members`，不记录令牌、证明正文和完整回执。不要把测试机登录材料带入正式环境。

## 自检与证据

在项目根运行 `python -B -m unittest discover -s tests -v`。完整复现需可信本地 Lean 4.36.0 和 PMEV，分别由 `PM_BENCH_LEAN` 与 `PMEV_TEST_SERVER` 指定。无 Unix 域套接字的 Windows 跳过 1 项。本地教程自检可用 `python -B -m proofmesh_orchestrator.bench --smoke`。

- [浏览器操作记录](evidence/member-browser.json)与[真实 Lean 结果](evidence/browser-lean-evidence.json)。桌面 1320 × 900，手机 390 × 852。最初测试接头只接受首轮编号，第二轮停在预检。限定为相同模板并允许 Host 分配的数字编号后，重启隔离环境，连续两轮通过。
- [名额对照](evidence/quota-evidence.json)记录两次核验前后领取。暂不具备提交即返还名额的条件。
- [测试记录](evidence/member-tests.txt)共 81 项，80 通过，1 跳过。[评审探针](evidence/member-review.json)和[教程实测](evidence/member-smoke.json)均已复跑。
- [上版评审与修正](REVIEW_RESULTS.md)和[接口调研](ROOT_PILOT.md)保留原时点记录。新旧页面运行范围以本文为准。
