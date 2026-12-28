// @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"use strict";
const $ = id => document.getElementById(id);
const base = "/api/v4/projects/edge-lab-r1/work/";
const statusText = {passed:"本地通过", open:"可领取", claimed:"已领取", blocked:"待解锁"};
let state, node = "even", negative = false, busy = false, offset = 0;

function tag(name, text, className="") {
  const e = document.createElement(name);
  e.textContent = text;
  e.className = className;
  return e;
}
function message(text="", failed=false) {
  $("notice").hidden = !text;
  $("notice").textContent = text;
  $("notice").classList.toggle("fail", failed);
}
function member() {
  return $("member").value.trim();
}
async function request(path, data) {
  const options = {cache:"no-store"};
  if (data !== undefined) {
    if (!/^[A-Za-z][A-Za-z0-9_-]{0,23}$/.test(member()) || /^pmt_/i.test(member()))
      throw Error("请填写本地英文昵称，如 Ada 或 Lin。不要输入令牌。");
    options.method = "POST";
    options.headers = {"Content-Type":"application/json", "X-Lab-Member": member()};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const value = await response.json();
  if (!response.ok) throw Error(value.error || "获取数据失败");
  return value;
}
function pick(id) {
  if (busy) return;
  node = id;
  negative = false;
  message();
  tab(false);
  render();
}
function tab(log) {
  $("tasks").hidden = log;
  $("history").hidden = !log;
  $("log-tab").classList.toggle("active", log);
  $("tasks-tab").classList.toggle("active", !log);
}
function selected() { return state.items.find(i => i.node === node); }
function renderCode(text) {
  const tokens = text.split(/(\b(?:import|theorem|by|decide|exact)\b|\b\d+\b|EdgeLab\.\w+)/);
  $("code").replaceChildren(...tokens.map((x,i) => i%2 ?
    tag("span",x,/^\d/.test(x)?"num":x.startsWith("EdgeLab.")?"fn":"kw") : document.createTextNode(x)));
}
function clock(poll=false) {
  if (!state) return;
  const w = selected();
  const remaining = Math.ceil((w.expires_at || 0) - Date.now()/1000 - offset);
  $("lease").textContent = w.holder_id ? w.holder_id + " · " + Math.max(0,remaining) + " 秒" : "";
  if (poll && !busy && $("conn").classList.contains("ok") && state.items.some(i => i.expires_at && i.expires_at <= Date.now()/1000 + offset)) {
    run(load);
  }
}
function renderSplit(s) {
  const waiting = s && s.phase !== "approved";
  $("proposal").hidden = !s;
  $("auto").hidden = Boolean(s);
  $("root-only").disabled = busy;
  $("go").hidden = Boolean(waiting);
  for (const id of ["map-even","map-odd"]) {
    $(id).hidden = Boolean(waiting);
    $(id).disabled = Boolean(waiting);
  }
  document.querySelector(".map").classList.toggle("only-root", Boolean(waiting));
  if (!s) return;
  const pending = s.phase==="pending";
  const canReview = s.reviewers.includes(member()) && member().toLowerCase() !== (s.proposer||"").toLowerCase();
  $("phase").textContent = {new:"仅根题", pending:"待审核", returned:"已退回", approved:"已拆分"}[s.phase];
  $("summary").textContent = s.owner+" 创建根题。拆题方案为分别证明 1000 和 1001 的余数，再用 And.intro 合并。";
  const prefix = s.proposer ? s.proposer+" 提案"+(s.reviewer?" · "+s.reviewer+" 审核":"")+"。":"";
  $("review-info").textContent = prefix+(pending ? "请切换到未提案的审核员 Bob 或 Cara，审批后才会创建子题。" :
    waiting ? "选择昵称后提交预设方案。审核员为 Bob 和 Cara，不能自审。" :
    "请用不同昵称分别领取两道子题。全部通过后再领取合并题。") + " 昵称仅用于本地演示。";
  $("propose").hidden = !waiting || pending;
  $("propose").disabled = busy;
  $("reject").hidden = $("approve").hidden = !pending;
  $("reject").disabled = $("approve").disabled = busy || !canReview;
  document.querySelectorAll("[data-user]").forEach(b=>{
    b.classList.toggle("current",b.dataset.user===member());
    b.disabled=busy;
  });
}
function render() {
  if (!state) return;
  const {items, trials, edge, lean, split} = state;
  const waiting = split && split.phase !== "approved";
  renderSplit(split);
  if(!items.some(i=>i.node===node)) {node=items[0].node;negative=false;}
  const passed = items.filter(i => i.status==="passed").length;
  $("round").textContent = "第 " + state.round + " 轮 · "+(split?"协作":"教程");
  $("progress").textContent = waiting ? "等待拆题审批" : passed+" / 3 通过";
  $("open").textContent = items.filter(i=>i.status==="open").length + " 个可领取";
  $("lean").textContent = lean.available ? "Lean "+lean.version+" 就绪" : "Lean 未就绪";
  $("lean").className = lean.available?"ok":"warn";
  $("edge").textContent = edge.ok ? "PMEV 队列自检通过" : edge.ok===false?"PMEV 自检失败":"PMEV 未启用";
  $("edge").className = edge.ok ? "ok":edge.ok===false?"warn":"";
  $("lean-detail").textContent = lean.available ?
    "固定样例由 Lean "+lean.version+" 在本机编译。反例故意使用错误的证明，编译失败后可以重新领取。" : lean.reason;
  $("edge-detail").textContent = edge.ok ?
    "启动时已用独立 PMEV 中心实测入队、重放和冲突 409。任务保持 queued，未启动远程 Worker。自检实例已关闭。" : edge.detail;
  $("auto").disabled = busy || !lean.available || passed===3;
  $("member").disabled = busy;
  $("restart").disabled = busy;
  $("refresh").disabled = busy;
  $("work").replaceChildren();
  items.forEach((i,idx)=>{
    const button = tag("button","","row"+(i.node===node?" selected":""));
    const title = tag("b",i.title);
    title.prepend(tag("span",waiting?"根题":"0"+(idx+1)));
    button.append(title,tag("span",statusText[i.status],"badge "+i.status),
                  tag("small",waiting?"审批通过后才会创建子题":i.holder_id ? "领取人 · "+i.holder_id : i.deps.length?"依赖 01、02":"独立叶子任务"));
    button.onclick = ()=>pick(i.node);
    button.disabled=busy;
    $("work").append(button);
    const map=$("map-"+i.node);
    map.className=i.status+(i.node===node?" selected":"");
    map.disabled=busy;
    map.title=i.title+" · "+statusText[i.status];
    if ($("line-"+i.node)) $("line-"+i.node).classList.toggle("passed",i.status==="passed");
  });
  const w=selected(), own=w.holder_id===member(), locked=w.status==="blocked", done=w.status==="passed";
  const note = trials.find(r=>r.work_id===w.work_id);
  $("title").textContent=w.title;
  $("state").replaceChildren(tag("span",statusText[w.status],"badge "+w.status));
  $("description").textContent={
    even:"证明 1000 除以 2 的余数为 0。",odd:"证明 1001 除以 2 的余数为 1。",
    pair:"引用两条已通过的叶子证明，用 And.intro 构造合取命题。"
  }[node];
  if (waiting) {
    $("description").textContent = "先审核拆题方案，再由两个不同昵称分别完成两条证明。";
    negative=false;
  }
  document.querySelector(".options").hidden=Boolean(waiting);
  renderCode(negative?w.source.slice(0,-w.positive.length-1)+w.negative+"\n":w.source);
  $("good").classList.toggle("active",!negative);
  $("bad").classList.toggle("active",negative);
  $("bad").disabled=$("good").disabled=busy||done;
  $("release").hidden=!own;
  $("release").disabled=busy;
  $("go").textContent=done?(passed===3?"查看记录":"下一题"):locked?"待解锁":own?"提交验证":w.holder_id?"他人已领取":"领取任务";
  $("go").disabled=busy||locked||(!done&&(!lean.available||Boolean(w.holder_id&&!own)));
  $("hint").textContent=waiting?"请先在上方完成提案和审批。":locked?"先完成两道叶子任务。":done?(passed===3?"本轮已通过全部三题。":"当前结论已保存。"):
    w.holder_id&&!own?"请等待租约释放。":negative?"反例预期编译失败。":own?"提交后调用本机 Lean。":"本地租约有效期 5 分钟。";
  $("result").hidden=!note;
  if (note) {
    $("result").textContent="上次提交 · "+note.author_id+"　"+note.local_result.detail;
    $("result").className=note.local_result.passed?"":"fail";
  }
  $("count").textContent=trials.length;
  $("records").replaceChildren();
  if (!trials.length) $("records").append(tag("p","暂无验证记录。领取任务并提交，或点击「一键跑通」。"));
  for (const rec of trials) {
    const d=tag("details",""), result=rec.local_result;
    const summary=tag("summary",rec.work_id+" · "+rec.author_id);
    summary.append(tag("span",result.passed?"本地通过":"编译拒绝","badge "+(result.passed?"passed":"fail")),
                   tag("small",new Date(rec.checked_at*1000).toLocaleString("zh-CN")));
    d.append(summary,tag("p",[result.detail,"Lean "+result.version+" · 租约代次 "+rec.lease_epoch,
      "请求 "+rec.request_id,"交付 "+rec.delivery_id,"源码 SHA-256 "+rec.source_sha256,
      "正式状态 unverified · 无签名"].join("\n")));
    $("records").append(d);
  }
  clock();
}
async function load() {
  state=await request("/lab/state");
  offset=state.server_time-Date.now()/1000;
  $("conn").classList.add("ok");
  render();
}
async function run(action) {
  if (busy) return;
  busy=true;
  render();
  try { await action(); }
  catch(err) {
    message(err.message || "连接中断，请刷新对账。",true);
    try { await load(); } catch { $("conn").classList.remove("ok"); }
  } finally { busy=false;render(); }
}
async function claim() {
  const w=selected();
  await request(base+w.work_id+"/claim",{work_version:w.work_version,expected_epoch:w.lease_epoch});
  await load();
  message("已领取「"+w.title+"」，可以提交验证。");
}
async function deliver() {
  const w=selected();
  if(w.holder_id!==member()) throw Error("请先使用当前昵称领取任务。");
  const body={...w.samples[negative?1:0],request_id:crypto.randomUUID()};
  message("正在编译「"+w.title+"」…");
  const rec=await request(base+w.work_id+"/deliveries",body);
  await load();
  const ok=rec.local_result.passed;
  negative=false;
  message(ok?"「"+w.title+"」本地编译通过。":"反例未通过。可重新领取并提交正例。",!ok);
  return ok;
}
$("go").onclick=()=>run(async()=>{
  const w=selected();
  if (w.status==="passed") {
    const next=state.items.find(i=>i.status!=="passed"&&i.status!=="blocked");
    if (next) {node=next.node;negative=false;message();} else tab(true);
  } else if(w.status==="open") await claim();
  else await deliver();
});
$("release").onclick=()=>run(async()=>{
  const w=selected();
  await request(base+w.work_id+"/release",{lease_epoch:w.lease_epoch});
  await load(); message("任务已释放。");
});
$("auto").onclick=()=>run(async()=>{
  tab(false); negative=false;
  await load();
  if (state.split) throw Error("当前处于协作演练，请分别领取任务。");
  for(const i of state.items){
    node=i.node;
    const w=selected();
    if(w.status==="passed") continue;
    if(w.status==="open") await claim();
    if(w.holder_id && w.holder_id!==member()) throw Error("任务已由 "+w.holder_id+" 领取，未抢占租约。");
    if(!await deliver()) return;
  }
  message("本轮 3 / 3 通过。两条叶子证明已合并，可查看验证记录。");
});
$("good").onclick=()=>{negative=false;render();};
$("bad").onclick=()=>{negative=true;render();};
$("refresh").onclick=()=>run(async()=>{await load();message("已刷新。");});
$("member").oninput=render;
$("copy").onclick=async()=>{
  try {await navigator.clipboard.writeText($("code").textContent);message("源码已复制。");}
  catch {message("无法访问剪贴板，请选中源码复制。",true);}
};
$("tasks-tab").onclick=()=>tab(false);
$("log-tab").onclick=()=>tab(true);
$("about").onclick=()=>$("info").showModal();
let createRoot=false;
function newRound(root){
  createRoot=root;
  $("new-title").textContent=root?"仅创建一个根题？":"开始新一轮教程？";
  $("new-info").textContent=(root?"先提交固定的拆题与合并方案，再换一个昵称审批。":"重新创建两道叶子题和合并题。")+"历史记录保留，当前有租约时须先交付或释放。";
  $("new-round").showModal();
}
$("restart").onclick=()=>newRound(false);
$("root-only").onclick=()=>newRound(true);
document.querySelectorAll("[data-user]").forEach(b=>b.onclick=()=>{
  $("member").value=b.dataset.user;message();render();
});
function review(action){
  return run(async()=>{
    const s=state.split;
    await request("/lab/reviews",{round:state.round,revision:s.revision,template:s.template,action});
    node=action==="approve"?"even":"pair";negative=false;tab(false);await load();
    message({propose:"已提交。请切换到另一名审核员。",approve:"已批准。两道叶子题已创建。",return:"已退回，请重新提案。"}[action]);
  });
}
$("propose").onclick=()=>review("propose");
$("approve").onclick=()=>review("approve");
$("reject").onclick=()=>review("return");
$("confirm").onclick=()=>run(async()=>{
  await request(createRoot?"/lab/root-rounds":"/lab/rounds",{round:state.round});
  node=createRoot?"pair":"even";negative=false;tab(false);await load();
  message(createRoot?"已创建根题，子题需在审核通过后创建。":"新一轮已创建。");
});
document.querySelectorAll("[data-node]").forEach(b=>b.onclick=()=>pick(b.dataset.node));
setInterval(()=>clock(true),1000);
run(load);
