# 边缘验证试验田 · 本机原型

项目 `edge-lab-r1`，采用 `lean4-proof` 0.1.0 清单。目标是让成员打开页面就能领取并验证一组固定小题，观察叶子依赖、过期租约、失败重试和结果查询。仅在本机使用，不需要账号和令牌。

## 开始

1. 在已安装 Python 3.11+ 和 Lean 4.36.0 的机器上解压。Windows 双击根目录的 `start-edge-lab.cmd`。若研究台已启动，会打开现有页面。若自行启动，请保留终端窗口，结束时按 Ctrl+C。
2. 浏览器打开 [本地研究台](http://127.0.0.1:8770/)。默认昵称为 Ada，可改为其他英文昵称。页面仅绑定本机 IPv4 回环地址。
3. 如果已有 3/3 记录，点击“新一轮”。点击“一键跑通”，应先验证 1000 和 1001 各自除以 2 的余数，再用 `And.intro` 合并结论。进度到 3/3 后查询“验证记录”。
4. 也可以单独选中第一题，选“反例”，领取并提交。Lean 应拒绝该证明。重新领取并切换到正例即可继续。使用另一昵称不能接管有效期内的租约，租约期为 300 秒。
5. 点击“导出记录”，下载项目配置、Host v4 请求预览、PMEV 样例和最近 50 条本机结果。导出含本地昵称，外发前自行检查。

若默认端口已占用，可在解压目录执行以下命令，终端会显示随机分配的地址。

```powershell
python -X utf8 -B -m proofmesh_orchestrator.bench --open --port 0
```

默认查找 `~/.elan/toolchains/leanprover--lean4---v4.36.0/bin/lean`（Windows 为 `lean.exe`）。也可设置 `PM_BENCH_LEAN` 指向工具链里的可执行文件绝对路径。程序不会调用 elan 自动安装。数据库保存在用户目录的 `.proofmesh-edge-lab/review-r2/local_trials.sqlite3`，可用 `--state` 指定其他目录。新一轮保留旧记录，不会重置存量数据库。

## 单根协作演练

评审修订版使用单独的本机端口和数据库，原教程可继续使用。“新一轮教程”恢复两叶一根的预置任务。

1. 选择“仅创建根题”。当前轮只有合并题，未批准前不创建子题，提前领取返回 409。
2. Ada 提交预设的两叶合取方案。换 Bob 审核，点击“批准并创建两题”。也可先退回再提。Bob、Cara 是本地模拟审核员，提案人不能自审。旧版本审批返回 409。
3. 切换为 Ada，领取并完成偶数题。切换为 Bob，完成奇数题。相同昵称不能同时领取两个子题，也不能承包另一题。任意一题未通过时，根题保持锁定。
4. 两题完成后提交合并题。页面直接采用编排器生成的合并证明，整份源码交给 Lean。所有记录仍为本机结果。

协作轮通过 `POST /lab/root-rounds` 和 `POST /lab/reviews` 操作，方案包含固定子题、合并方法和内容摘要。服务端只执行固定模板，不接受用户输入的任意 Lean。角色是演示约定，绝不可当作站内鉴权。真实成员验收见 [单根试点](ROOT_PILOT.md)。

## 本轮实测边界

| 组件 | 运行内容 |
| --- | --- |
| ProofMesh Orchestrator | 使用仓库的 `LogicalDag`、`compile_dag` 和 `HttpEndpointClient`。图有两个叶子、一个根、两条依赖 |
| ProofMesh Host | 复用 Host 的 `bench-lean4.json`。清单已通过 `check-bench-manifest` 检查。工作、领取与交付由本地 SQLite 和一组 v4 风格 HTTP 路由演示，昵称不具备正式鉴权能力 |
| Lean 4.36.0 | 真实编译后端预设源码，固定正例与错误证明，不接受任意 Lean 输入。启动异常或超时不计为反例被拒绝 |
| PMEV | 可选。若提供可执行文件，在独立临时目录启动一次回环 L1 中心，以第一题正例实测入队、原请求重放、同编号冲突和状态查回。随后关闭实例，不使用常驻服务 |
| 正式验证 | 未连接正式项目、PostgreSQL、远程 Worker 或回执签发链。PMEV 自检应停在 `queued`、尝试 0 次，无签名。页面显示的本地通过不改变 `verification_status=unverified` |

本机启动脚本在相邻目录找到 `ProofMesh-Edge-Verifier/target/debug/pmev-server.exe` 时自动启用队列自检。也可显式设置 `PM_BENCH_SERVER` 指向可信本地二进制。分发包仅含源码和静态资源，不含 Python、Lean、PMEV 二进制、数据库、私钥或成员令牌。缺少 PMEV 时可运行本地 Lean 路线，页面会提示 PMEV 未启用。

## 可复测命令

在编排器仓库根目录使用 PowerShell。第一条自检创建临时项目，独立于页面上的历史。

```powershell
python -X utf8 -B -m proofmesh_orchestrator.bench --smoke

$env:PMEV_TEST_SERVER = (Resolve-Path ..\ProofMesh-Edge-Verifier\target\debug\pmev-server.exe).Path
python -X utf8 -B -m proofmesh_orchestrator.bench --smoke --edge-server "$env:PMEV_TEST_SERVER"
python -X utf8 -B -m unittest discover -s tests -v
```

原版 2026-12-28 Windows 实测，Python 3.14。修订版复测见[本轮评审结论](REVIEW_RESULTS.md)。HTTP 自检先尝试领取未解锁根题，返回 409。随后错误证明被拒绝，两条叶子及根证明依次通过，每笔重放得到原交付且不重复记账。PMEV 实例首次入队返回 `enqueued`，重放返回 `replayed`，冲突为 HTTP 409。Chrome 实点“一键跑通”显示 3/3 和三条记录。全仓 31 项测试中 30 项通过，1 项因 Windows 缺少 Unix 域套接字支持跳过。

## 接入约定

- `GET /lab/state` 返回当前轮次、任务、样例候选和最近的本机记录。`GET /lab/export` 仅导出，不自动投递。
- 项目根为 `/api/v4/projects/edge-lab-r1`。支持读取项目、`GET /work?claimable=true`、`GET /work/{id}`、`POST /work/{id}/claim`、`POST /work/{id}/deliveries` 和 `GET /deliveries/{id}`。
- 写请求仅接收 JSON，使用 `X-Lab-Member` 本地昵称。服务端按成员、请求号和交付内容去重。领取后编译，写入时再次核对轮次、租约代次、持有人与到期时间。
- `POST /work/{id}/release` 和 `POST /lab/rounds` 为演示控制。真实 Host 集成时需使用实际成员身份、项目权限、工作版本与租约。教程导出只预置两条叶子任务示例，协作轮导出根目标与审批状态。两者均不自动导入站内项目。
- 该服务没有多用户安全边界，禁止映射到公网或将任意源码送入本机编译器。
