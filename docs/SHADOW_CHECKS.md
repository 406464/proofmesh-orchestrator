# 三种只读检查

仅适用于原生 `pmev-shadow` 的 `shadow.db`。西邮旧链的 `observations.sqlite` 结构不同。只在可信本机目录使用。优先检查 SQLite Online Backup 生成的一致性副本，不单拷正在写入的 WAL 主文件。所有命令均不触碰线上路由，结果不能代替发布审批。

## 试跑期间看进度

```sh
python -B -m proofmesh_orchestrator summarize-shadow --shadow-db ./shadow.db
python -B -m proofmesh_orchestrator summarize-shadow --shadow-db ./shadow.db --min-compared 1000
```

读取整本账。保留提交与去重作业两种计数。可选的正整数目标只影响 `target_met`。不要求跑满 72 小时或 3,000 笔，也不输出发布或排空结论。退出 0 仅表示成功统计，应另看 `findings`、差异与缺口。即使目标达到，也不能推断真实流量覆盖、通知隔离、连续运行或未记账的请求已经核对。

| 字段 | 含义 |
|---|---|
| `shadow_inflight_jobs` | 原生 PMEV 待决队列，作业的 `class IS NULL` |
| `closed_uncompared_jobs` | 已结束但不能作为正式同判样本的预期差异和无结论记录，包括未镜像及超时 |
| `unknown_shadow_jobs` | 非空终态无法解释，或字段不足以认定为有效正式裁决 |
| `divergences` | 作业裁决和各次提交中的分歧事件总数 |
| `submission_gaps` | 缺少对应作业、时间关系错误或两端受理信息不一致的提交次数 |

历史未镜像作业不会被报成当前在跑。当前待决即使还没有任一端的裁决也计为在途。未决、未知、分歧与未比较都不计为同判。未知数据库、损坏记录或超出读取上限时不能按零处理。

## 正式观察窗口

```sh
python -B -m proofmesh_orchestrator audit-shadow --shadow-db ./shadow.db --evidence ./evidence.json --pending-notices 0
```

上例的 0 必须替换为实测通知积压数。沿用 dev 正式审计条件，窗口至少 72 小时，至少 3,000 个有效正式作业。若只想使用其他样本量观察进度，使用上一节。以下两种证据的时间范围不同，不要混填。

1. 已封存窗口沿用 dev 的 `WindowEvidence`。JSON 顶层给出 `start_ms`、`end_ms`、`uninterrupted`、`ingress`、`protocol_errors`、`candidate_notifications`、`verified_receipt_pairs`、`old_history_reverified` 和 `rollback_ms`。时间为 Unix 毫秒，差值与指定窗口一致。命令读取这个区间的记录，库级丢失计数仍须检查。两个布尔项均为真，两项异常计数均为零，退回实测耗时为正，验签对数与去重请求数相等。
2. 专用整库观察在顶层给出 `host_counts`（各通道映射至 [提交次数, 去重作业数]）、`observation_start_ms`、`observation_end_ms`、`sampled_at_ms`、`interruptions`、`pending_quarantine_notices`，另将第 1 项完整证据置于 `window` 对象。窗口起止一致，终点与采样在最近 60 秒之内，采样不早于终点，中断和积压为零。专用账本首尾提交需覆盖指定时长，夹入窗口外数据则另行核对。只有分通道总量、没有逐笔入口证据的旧文件不足以通过。

两种输入的 `ingress` 都是独立记录的数组。每项为 `lane`、`id_hash`（请求编号 SHA-256）、`request_sha256`（代理使用的请求摘要）、`sends`（含重试的正整数次数）。每通道每个编号只写一项。禁止从待审库反填。检查器只对账，外部验签、通知、不中断和退回情况仍需独立留证。

## 停派以后查排空

```sh
python -B -m proofmesh_orchestrator check-drain --shadow-db ./shadow.db --stats ./outgoing.json
```

提供旧端实测 `dispatch_stopped`、`sampled_at_ms`、`queued_jobs`、`leased_jobs`、`busy_slots`、`active_leases` 和 `pending_quarantine_notices`。采样新鲜度为 60 秒。没有完整的停派、排队、租约或忙碌数据时，`outgoing_drained` 为未知。旧端空闲与对照证据齐备分开呈现。例如旧端已排空且只剩一条历史未镜像结果，旧端排空为真、影子在途为 0、已结束未比较为 1，保守的 `ready_to_switch` 仍为假。这个字段仅表示本项检查，不能独立授权切换。

外部数据库只读，单次最多 10 万作业、50 万次提交。证据 JSON 限 32 MiB，不允许重复字段。格式或参数错误退出 2，缺证或核对失败退出 1。不要将原始入口、凭据、私钥和证明正文贴入公开报告。
