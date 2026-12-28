// @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"use strict";

(() => {
  const byId = id => document.getElementById(id);
  const nonce = location.hash.slice(1);
  if (location.hash) history.replaceState(null, "", location.pathname);

  const actors = { proposer: "A · 提案人", planner: "B · 规划员" };
  const stages = {
    new: ["等待创建根题", 0], open: ["等待提交拆题方案", 1],
    verifying: ["正在核验合并证明", 1], pending: ["方案待人工审核", 2],
    rejected: ["方案已退回", 1], approved: ["已批准拆题", 3],
    preflight: ["根题预检通过", 5], merged: ["根题已合并", 5], blocked: ["流程暂停", -1],
  };
  const statuses = {
    MISSING: "尚未创建", OPEN: "开放", LEASED: "已领取", VERIFIED: "已核验",
    DECOMPOSED: "已拆分", PRUNED: "已剪除", NEEDS_REPLAN: "需重拆",
    VERIFYING: "验证中，暂不可领取", MERGED: "已合并", MERGE_FAILED: "合并失败",
    BLOCKED: "暂不可用", FAILED: "未通过", PENDING: "等待中",
  };
  const jobs = {
    none: ["本会话暂无记录", ""], pending: ["核验中", "wait"], passed: ["已通过", "pass"],
    rejected: ["未通过", "fail"], unknown: ["待对账", "wait"], fault: ["环境故障", "fail"],
  };
  const labels = {
    create: "仅创建根题", propose: "提交拆题方案", approve: "批准并创建两题", reject: "退回方案",
    claim_even: "领取偶数题", claim_odd: "领取奇数题", submit_even: "提交证明", submit_odd: "提交证明",
    return_quota: "提前归还名额", release_even: "释放租约", release_odd: "释放租约",
    fail_even: "提交错误示例", fail_odd: "提交错误示例", reconcile: "查询作业并对账",
  };
  const roleActions = {
    proposer: ["propose", "claim_even", "submit_even", "fail_even", "release_even", "reconcile", "return_quota"],
    planner: ["create", "approve", "reject", "claim_odd", "submit_odd", "fail_odd", "release_odd", "reconcile", "return_quota"],
  };
  const dialog = byId("confirm");
  let state = null;
  let busy = false;
  let stale = true;
  let decision = null;

  function display(value) {
    return String(value ?? "").replaceAll(nonce, "[已隐藏]")
      .replace(/pmt_[A-Za-z0-9_-]+|Bearer\s+\S+/gi, "[已隐藏]")
      .replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, "");
  }

  function message(value) {
    byId("feedback").textContent = value;
  }

  function showError(value) {
    byId("error").textContent = value;
    byId("error").hidden = !value;
  }

  function available(action) {
    if (!state || stale || !roleActions[state.actor].includes(action) || !state.actions.includes(action)) return false;
    if (action.startsWith("release_")) {
      const item = state.items.find(row => row.node === action.slice(8));
      return item?.holder === "me" && item.status === "LEASED" && item.job === "rejected";
    }
    return true;
  }

  function checkState(data) {
    if (!data || !Object.hasOwn(actors, data.actor) || !Object.hasOwn(stages, data.phase)
        || typeof data.actor !== "string" || typeof data.phase !== "string"
        || !Number.isSafeInteger(data.revision) || data.revision < 0
        || typeof data.task_id !== "string" || !data.task_id || typeof data.notice !== "string"
        || typeof data.glue_proof !== "string" || !Array.isArray(data.actions) || !Array.isArray(data.items)
        || data.items.length !== 3 || (state && (data.actor !== state.actor || data.task_id !== state.task_id))) return false;
    return ["pair", "even", "odd"].every(node => {
      const matches = data.items.filter(item => item && item.node === node);
      const item = matches[0];
      return matches.length === 1 && typeof item.statement === "string" && typeof item.status === "string"
        && ["me", "other", "none"].includes(item.holder)
        && (item.epoch === null || Number.isSafeInteger(item.epoch))
        && typeof item.job === "string" && Object.hasOwn(jobs, item.job);
    });
  }

  function paintStatus(badge, status) {
    badge.textContent = Object.hasOwn(statuses, status) ? statuses[status] : "待核对";
    badge.className = "badge";
    if (["MERGED", "VERIFIED", "DECOMPOSED"].includes(status)) badge.classList.add("pass");
    if (["LEASED", "PENDING", "VERIFYING"].includes(status)) badge.classList.add("wait");
    if (["FAILED", "MERGE_FAILED", "NEEDS_REPLAN"].includes(status)) badge.classList.add("fail");
  }

  function paintLeaf(item) {
    const card = byId(item.node);
    paintStatus(card.querySelector(".badge"), item.status);
    card.querySelector("pre").textContent = display(item.statement) || "等待拆题方案";
    const owner = { me: "我", other: "他人", none: "未领取" }[item.holder];
    const epoch = item.epoch > 0 ? " · 第 " + item.epoch + " 代" : "";
    const held = item.holder === "none" && item.status !== "OPEN" ? "无" : owner;
    const quota = {available: "占用名额，可选择归还", waiting: "占用名额，等待结案",
      returned: "已归还名额", unknown: "暂不可领取"};
    card.querySelector(".lease").textContent = item.status === "VERIFYING"
      ? (quota[item.quota] || "暂不可领取") + epoch : held + epoch;
    const [result, tone] = jobs[item.job];
    const job = card.querySelector(".job");
    job.textContent = item.job === "none" && item.status === "MISSING" ? "—" : result;
    job.className = "job " + tone;
  }

  function render() {
    const items = Object.fromEntries(state.items.map(item => [item.node, item]));
    const [title, stage] = stages[state.phase];
    byId("task-id").textContent = display(state.task_id);
    byId("actor").textContent = actors[state.actor];
    byId("phase").textContent = title;
    byId("notice").textContent = state.phase === "preflight"
      ? "预检通过不等于正式合入，最终状态以 Host 的合并记录为准。"
      : display(state.notice);
    const ready = ["even", "odd"].every(node => items[node].status === "VERIFIED");
    const index = stage === 3 && ready ? 4 : stage;
    if (index === 4) byId("phase").textContent = "两题已核验，等待根题合并";
    [...byId("steps").children].forEach((step, i) => {
      step.classList.toggle("done", i < index);
      if (i === index) step.setAttribute("aria-current", "step");
      else step.removeAttribute("aria-current");
    });
    paintStatus(byId("root-state"), items.pair.status);
    byId("pair").textContent = display(items.pair.statement) || "等待创建根题";
    byId("glue").textContent = display(state.glue_proof) || "等待提交方案";
    byId("root-job").textContent = items.pair.job === "none" ? "" : "核验 · " + jobs[items.pair.job][0];
    paintLeaf(items.even);
    paintLeaf(items.odd);

    for (const area of document.querySelectorAll("#board .actions")) area.replaceChildren();
    for (const action of roleActions[state.actor].filter(available)) {
      const target = action.endsWith("_even") ? "even" : action.endsWith("_odd") ? "odd" : null;
      const area = target ? byId(target).querySelector(".actions") : byId("controls");
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.action = action;
      button.textContent = labels[action];
      if (action === "reject" || action.startsWith("fail_")) button.className = "danger";
      else if (action !== "reconcile") button.className = "primary";
      button.addEventListener("click", () => choose(action));
      area.append(button);
    }
    byId("board").hidden = false;
  }

  function lockControls() {
    byId("refresh").disabled = busy;
    byId("copy").disabled = busy || !state || display(state.task_id) !== state.task_id;
    for (const button of document.querySelectorAll("#board button")) button.disabled = busy || stale;
    byId("board").setAttribute("aria-busy", String(busy));
  }

  async function request(action = null, confirmed = false) {
    if (busy || dialog.open || (action && !available(action))) return;
    const review = action === "approve" || action === "reject" || action === "return_quota";
    if (review && !confirmed) return;
    busy = true;
    lockControls();
    showError("");
    message(action ? "正在处理，请勿重复操作…" : "正在读取任务…");
    const options = {
      method: action ? "POST" : "GET", headers: { "X-Lab-Session": nonce },
      credentials: "omit", cache: "no-store", redirect: "error", mode: "same-origin",
      referrerPolicy: "no-referrer",
    };
    if (action) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify({ action, revision: state.revision, ...(review ? { confirm: true } : {}) });
    }
    const abort = new AbortController();
    const timeout = setTimeout(() => abort.abort(), 90000);
    options.signal = abort.signal;
    let problem = action ? "未能确认操作结果，请先刷新状态核对。" : "无法读取状态，请检查本机服务。";
    try {
      const response = await fetch(action ? "/member/action" : "/member/state", options);
      const data = await response.json();
      if (response.status !== 200) {
        if (typeof data?.error === "string" && data.error.trim()) {
          problem = display(data.error).slice(0, 240) + (action ? " 请刷新状态后核对。" : "");
        }
        throw new Error();
      }
      if (!checkState(data)) {
        problem = "任务或身份信息不一致，已暂停操作。请重新打开本机启动链接。";
        throw new Error();
      }
      state = data;
      stale = false;
      render();
      message("");
    } catch {
      stale = true;
      message(state ? "页面保留上次读取的状态，已暂停操作。" : "");
      showError(problem);
    } finally {
      clearTimeout(timeout);
      busy = false;
      byId("connection").classList.toggle("online", !stale);
      lockControls();
    }
  }

  function choose(action) {
    if (busy || dialog.open || !available(action)) return;
    const approve = action === "approve";
    const review = approve || action === "reject";
    const returning = action === "return_quota";
    if (!review && !returning && !action.startsWith("fail_")) {
      request(action);
      return;
    }
    decision = { action, revision: state.revision };
    byId("dialog-title").textContent = returning ? "提前归还个人名额？" : approve ? "批准拆题方案？" : review ? "退回拆题方案？" : "提交错误示例？";
    byId("dialog-info").textContent = returning
      ? "确认后可领取其他题，原题继续由 Host 验证，贡献仍归原提交人。取消可保留名额等待结案。"
      : approve ? "请核对两道子题和合并证明。批准后由 Host 创建两道子题。"
      : review ? "退回后需由提案人重新提交，暂不创建子题。"
      : "这会向隔离 Host 提交一份故意写错的证明，并可能占用一次核验机会。";
    byId("dialog-code").textContent = returning
      ? byId(state.actor === "proposer" ? "even" : "odd").querySelector("pre").textContent
      : review
      ? ["even", "odd"].map(node => byId(node).querySelector("pre").textContent)
          .concat(byId("glue").textContent).join("\n")
      : byId(action === "fail_even" ? "even" : "odd").querySelector("pre").textContent;
    byId("commit").className = approve || returning ? "primary" : "danger";
    byId("commit").textContent = returning ? "确认归还名额" : approve ? "确认批准" : review ? "确认退回" : "确认提交错误示例";
    dialog.showModal();
    byId("cancel").focus();
  }

  if (location.protocol !== "http:" || location.hostname !== "127.0.0.1" || !/^[!-~]+$/.test(nonce)) {
    message("");
    byId("actor").textContent = "未连接";
    showError("请从本机启动链接打开成员页。整页重载后需要重新打开链接，日常同步请用“刷新状态”。");
    return;
  }
  byId("refresh").addEventListener("click", () => request());
  byId("copy").addEventListener("click", async () => {
    if (byId("copy").disabled) return;
    try {
      await navigator.clipboard.writeText(state.task_id);
      message("已复制任务编号。");
    } catch {
      message("复制未成功，请手动选中任务编号。");
    }
  });
  byId("cancel").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { if (!dialog.open) decision = null; });
  byId("commit").addEventListener("click", () => {
    const choice = decision;
    decision = null;
    dialog.close();
    if (choice && choice.revision === state.revision) request(choice.action, true);
  });
  request();
})();
