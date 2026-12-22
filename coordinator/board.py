"""Python hub board: same shell/sections/JS as the Worker board.

Mirrors the Worker render in cloudflare-worker/src/worker.js
(top bar, drawer menu, stat chips, task table + management,
results, group chat bubbles, dispatch, concurrency, stress tally,
event trace) so the VPS and Cloudflare boards look and behave the
same. Stylesheet is shared byte-for-byte via board_css.BOARD_CSS.
"""
import html
import json
import re
import time

from .board_css import BOARD_CSS

STATUS_ZH = {"running": "执行中", "pending": "待领取",
             "input_required": "待确认", "done": "已完成",
             "failed": "失败", "canceled": "已取消"}
STATUS_EN = {"running": "Running", "pending": "Pending",
             "input_required": "Input needed", "done": "Done",
             "failed": "Failed", "canceled": "Canceled"}
DISPLAY_NAMES = {"owner": "主人", "muse-main": "老大", "muse-2": "老二",
                 "muse-3": "老三", "muse-4": "老四", "muse-5": "老五",
                 "system": "系统", "all": "全体"}
AVATAR_CHARS = {"owner": "主", "muse-main": "大", "muse-2": "二",
                "muse-3": "三", "muse-4": "四", "muse-5": "五",
                "system": "系"}

EVENT_LABELS = {
    "task_created": "派活", "task_claimed": "领取",
    "task_done": "完成", "task_failed": "失败",
    "task_canceled": "取消", "input_required": "待确认",
    "task_requeued": "回收重派", "enroll_claimed": "成员入驻",
    "enroll_revoked": "撤销令牌", "worker_deleted": "删除成员",
    "secret_pubkey_registered": "登记公钥",
    "secret_sent": "发加密包", "secret_fetched": "取加密包",
    "secret_revoked": "撤销加密包",
    "worker_registered": "成员注册", "lock_claimed": "占锁",
    "lock_released": "放锁", "lock_conflict": "锁冲突",
    "schedule_dispatched": "定时派活",
    "worker_priority_set": "设优先级", "task_retried": "重试",
    "task_reassigned": "改派", "task_deleted": "删除任务",
}
_DETAIL_KEY_LABELS = {
    "title": "标题", "worker": "执行者",
    "assigned_worker": "执行者", "reason": "原因",
    "status": "状态", "error": "错误", "result": "结果",
    "priority": "优先级", "resource": "资源", "from": "来源",
    "to": "目标", "count": "数量",
}


def _detail_value(val):
    if val is None:
        return "空"
    if isinstance(val, bool):
        return "是" if val else "否"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, dict):
        for k in ("title", "name", "label", "status", "reason"):
            if val.get(k) not in (None, ""):
                return _detail_value(val[k])
        return f"{len(val)} 项"
    if isinstance(val, (list, tuple, set)):
        return f"{len(val)} 项"
    text = " ".join(str(val).split())
    return text[:40] + "…" if len(text) > 40 else text


def format_event_detail(detail):
    """Chinese readable key:value summary, never raw JSON."""
    if not detail:
        return "—"
    if not isinstance(detail, dict):
        return _detail_value(detail)
    parts = [f"{_DETAIL_KEY_LABELS.get(str(k), str(k))}："
             f"{_detail_value(v)}"
             for k, v in detail.items()
             if v not in (None, "")]
    summary = " · ".join(parts) or "—"
    return summary[:160] + "…" if len(summary) > 160 else summary

DEPLOY_BTN = ('<a class=deploy-btn href="https://deploy.workers.'
              'cloudflare.com/?url=https://github.com/jimu2000/'
              'muse-task-coordinator/tree/main/cloudflare-worker" '
              'target=_blank rel=noopener title="Deploy to Cloudflare'
              '（一键部署）">☁️ Deploy to Cloudflare</a>')
GITHUB_SVG = ('<svg viewBox="0 0 16 16" aria-hidden=true><path d="M8 0C3.58 0 0 '
              '3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19'
              '-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94'
              '-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72'
              ' 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64'
              '-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08'
              '-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2'
              ' .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51'
              '.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54'
              '.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01'
              ' 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>')


def esc(v):
    return html.escape(str(v if v is not None else ""), quote=True)


def status_badge(st):
    return ("badge-green" if st == "done" else
            "badge-red" if st in ("failed", "canceled") else
            "badge-amber" if st in ("input_required", "pending") else
            "badge-blue" if st == "running" else "badge-gray")


def status_label(st):
    return (f'<span data-zh="{esc(STATUS_ZH.get(st, st))}" '
            f'data-en="{esc(STATUS_EN.get(st, st))}">'
            f'{esc(STATUS_ZH.get(st, st))}</span>')


def display_name(n):
    return DISPLAY_NAMES.get(n, str(n or "?"))


def avatar_char(n):
    return AVATAR_CHARS.get(n, display_name(n)[-1:].upper())


def avatar_class(n):
    h = 0
    for c in str(n or "?"):
        h = (h * 31 + ord(c)) & 0xFFFFFFFF
    return "av" + str(h % 6)

def apply_base_path(text, base_path):
    """Prefix board-internal absolute URLs with the reverse-proxy
    subpath (X-Forwarded-Prefix, e.g. /muse).

    The board links tasks as /task/<id> and calls /api/...; served
    under https://host/muse/ those absolute paths escape the prefix
    and 404 at the domain root (owner report 2026-12-16: clicking a
    group-chat task title 404'd). nginx sub_filter only rewrote
    /api/, /login, /logout -- never /task/. Prefixing here makes the
    board correct with or without sub_filter (already-prefixed URLs
    no longer match the sub_filter patterns, so no double prefix).
    """
    pfx = str(base_path or "").strip().rstrip("/")
    if not pfx or ".." in pfx or not re.fullmatch(
            r"/[A-Za-z0-9/_-]+", pfx):
        return text
    for pat in ('"/api/', "'/api/", '"/task/', "'/task/",
                '"/logout"', "'/logout'", '"/login"', "'/login'",
                '"/setup"', "'/setup'"):
        text = text.replace(pat, pat[0] + pfx + pat[1:])
    for name in ("logout", "login", "setup"):
        text = text.replace("action=/" + name,
                            "action=" + pfx + "/" + name)
    text = text.replace('href="/#', 'href="' + pfx + "/#")
    text = text.replace("href='/#", "href='" + pfx + "/#")
    text = text.replace('href="/"', 'href="' + pfx + '/"')
    text = text.replace("href='/'", "href='" + pfx + "/'")
    return text


_BOARD_JS = """
<script>async function postJson(path,body){const tries=path.endsWith("/api/chat")?3:1;let lastErr;for(let i=0;i<tries;i++){try{const r=await fetch(path,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify(body)});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||r.status);return d;}catch(e){lastErr=e;if(i+1<tries)await new Promise(res=>setTimeout(res,600*(i+1)));}}throw lastErr;}
async function sendMsg(){const to=document.getElementById("msg-to").value;const text=document.getElementById("msg-text").value.trim();if(!text)return;const body=to.startsWith("thread:")?{thread_id:to.slice(7),text}:{to,text};try{await postJson("/api/chat",body);document.getElementById("msg-status").textContent="已发送";pollChat();}catch(e){document.getElementById("msg-status").textContent="发送失败："+e.message;}}
async function loadSettings(){const st=document.getElementById("settings-status");if(!st)return;try{const r=await fetch("/api/settings");const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);const src={stored:"看板设置（哈希存储）",env:"环境变量/Secret（改后转看板存储）",shared:"共享令牌（改后设主人令牌）",none:"未设置"}[d.owner_token_source]||d.owner_token_source;st.textContent="版本 v"+d.version+" · 主人令牌来源："+src;}catch(e){st.textContent="读取设置失败："+e.message;}}
function genOwnerToken(){const b=new Uint8Array(32);crypto.getRandomValues(b);const v=[...b].map(x=>x.toString(16).padStart(2,"0")).join("");document.getElementById("set-new-token").value=v;document.getElementById("set-new-token2").value=v;document.getElementById("settings-status").textContent="已生成新令牌，先复制保存到密码管理器，再点修改。";}
async function changeOwnerToken(){const cur=document.getElementById("set-cur-token").value.trim();const nw=document.getElementById("set-new-token").value.trim();const nw2=document.getElementById("set-new-token2").value.trim();const st=document.getElementById("settings-status");if(!cur||!nw){st.textContent="当前令牌和新令牌都要填";return;}if(nw!==nw2){st.textContent="两次新令牌不一致";return;}if(nw.length<32){st.textContent="新令牌至少 32 位随机字符";return;}if(!confirm("改完旧主人令牌和旧登录会话立即失效，用旧令牌的脚本/API 也要换新。确定修改？"))return;try{await postJson("/api/settings/owner-token",{current_token:cur,new_token:nw});document.getElementById("set-cur-token").value="";st.textContent="主人令牌已修改：旧令牌已失效，本浏览器已续登录。记得更新脚本/API 里的令牌。";loadSettings();}catch(e){st.textContent="修改失败："+e.message;}}
function saveChatTo(){try{localStorage.setItem("hub-chat-to",JSON.stringify([...document.querySelectorAll(".chip.on")].map(c=>c.dataset.to)));}catch(e){}}
function selectChatTo(list){const chips=[...document.querySelectorAll(".chip")];let want=(list||[]).filter(x=>chips.some(c=>c.dataset.to===x));if(!want.length)want=[chips.some(c=>c.dataset.to==="muse-main")?"muse-main":(chips.find(c=>c.dataset.to!=="all")||chips[0])?.dataset.to].filter(Boolean);if(want.includes("all"))want=["all"];chips.forEach(c=>c.classList.toggle("on",want.includes(c.dataset.to)));saveChatTo();}
function initChatTo(){let saved=null;try{saved=JSON.parse(localStorage.getItem("hub-chat-to")||"null");}catch(e){}selectChatTo(Array.isArray(saved)&&saved.length?saved:["muse-main"]);}
function toggleChip(el){if(el.dataset.to==="all"){document.querySelectorAll(".chip").forEach(c=>c.classList.remove("on"));el.classList.add("on");}else{document.querySelector('.chip[data-to="all"]')?.classList.remove("on");el.classList.toggle("on");if(!document.querySelector(".chip.on")){selectChatTo(["muse-main"]);return;}}saveChatTo();}
document.addEventListener("click",e=>{const row=e.target.closest?e.target.closest(".wx-row[data-from]"):null;if(!row)return;const from=row.dataset.from;if(!from||from==="owner"||from==="system"||from==="all")return;if(document.querySelector('.chip[data-to="'+from+'"]')){selectChatTo([from]);document.getElementById("chat-text")?.focus();}});
let chatPending=[];
function chatIsImage(f){return (f.type||"").startsWith("image/")||/\\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name||"");}
function renderChatPending(){const box=document.getElementById("chat-pending");if(!box)return;box.innerHTML=chatPending.map((f,i)=>'<span class=chat-pending-item>'+(f._url?'<img class=chat-pending-img src="'+f._url+'" alt="">':"📎 ")+escHtml(f.name)+' ('+Math.max(1,Math.round(f.size/1024))+'KB)<button type=button class=chat-pending-x onclick="removeChatPending('+i+')" title="移除">×</button></span>').join("");}
function chatAddFiles(list){for(const f of list){if(chatPending.length>=20){document.getElementById("chat-status").textContent="一次最多带 20 个文件";break;}if(chatIsImage(f)){try{f._url=URL.createObjectURL(f);}catch(e){}}chatPending.push(f);}renderChatPending();if(chatPending.length)document.getElementById("chat-status").textContent="已选 "+chatPending.length+" 个文件，点发送上传到群聊";}
function removeChatPending(i){const f=chatPending.splice(i,1)[0];if(f&&f._url)URL.revokeObjectURL(f._url);renderChatPending();}
document.getElementById("chat-text").addEventListener("paste",e=>{const items=[...(e.clipboardData?.items||[])].filter(i=>i.kind==="file");if(!items.length)return;e.preventDefault();chatAddFiles(items.map(i=>i.getAsFile()).filter(Boolean).map(f=>{if(f.name&&f.name!=="image.png")return f;try{return new File([f],"paste-"+Date.now()+".png",{type:f.type||"image/png"});}catch(err){return f;}}));});
async function sendChatBar(){const text=document.getElementById("chat-text").value.trim();if(!text&&!chatPending.length)return;const selEls=[...document.querySelectorAll(".chip.on")];const sel=selEls.map(c=>c.dataset.to);const selNames=selEls.map(c=>c.textContent.trim()).join("、");const body=sel.includes("all")?{to:"all",text}:{recipients:sel.length?sel:["muse-main"],text};const st=document.getElementById("chat-status");try{if(chatPending.length){const to=sel.length===1&&sel[0]!=="all"?sel[0]:"all";body.file_ids=[];for(const f of chatPending){st.textContent="上传中："+f.name;const up=await fetch("/api/files?name="+encodeURIComponent(f.name)+"&to="+encodeURIComponent(to),{method:"POST",headers:{"content-type":f.type||"application/octet-stream"},body:f});const uj=await up.json().catch(()=>({}));if(!up.ok)throw new Error("上传 "+f.name+" 失败："+(uj.error||up.status));body.file_ids.push((uj.file&&uj.file.id)||uj.id);}}const d=await postJson("/api/chat",body);const inp=document.getElementById("chat-text");inp.value="";inp.focus();chatPending.forEach(f=>{if(f._url)URL.revokeObjectURL(f._url);});chatPending=[];renderChatPending();const cf=document.getElementById("chat-file");if(cf)cf.value="";st.textContent="已发送给"+(selNames||"全体")+"，唤醒 "+(d.wake_tasks||[]).length+" 人";pollChat();}catch(e){st.textContent="发送失败："+e.message;}}
function visibleTaskCheckboxes(){return [...document.querySelectorAll("tr[data-search]")].filter(r=>r.style.display!=="none").flatMap(r=>[...r.querySelectorAll(".task-check")]);}function syncTaskSelection(){const n=document.querySelectorAll(".task-check:checked").length;const c=document.getElementById("task-selected-count");if(c)c.textContent="已选 "+n;const h=document.getElementById("task-select-all");if(!h)return;const v=visibleTaskCheckboxes();const vc=v.filter(x=>x.checked).length;h.checked=v.length>0&&vc===v.length;h.indeterminate=vc>0&&vc<v.length;}function selectAllTasks(){visibleTaskCheckboxes().forEach(x=>x.checked=true);syncTaskSelection();}function invertTaskSelection(){visibleTaskCheckboxes().forEach(x=>x.checked=!x.checked);syncTaskSelection();}function clearTaskSelection(){visibleTaskCheckboxes().forEach(x=>x.checked=false);syncTaskSelection();}function toggleSelectAllTasks(){const h=document.getElementById("task-select-all");if(h&&h.checked)selectAllTasks();else clearTaskSelection();}document.addEventListener("change",e=>{if(e.target&&e.target.classList&&e.target.classList.contains("task-check"))syncTaskSelection();});function filterTasks(){const q=document.getElementById("task-search").value.toLowerCase();document.querySelectorAll("tr[data-search]").forEach(r=>r.style.display=r.dataset.search.includes(q)?"":"none");syncTaskSelection();}
async function manageTask(id,action){if(action==="delete"&&!confirm("确定删除这个任务？非终态会先取消再删除，不可恢复。"))return;const body=action==="reassign"?{assigned_worker:document.getElementById("batch-target").value}:{};try{await postJson("/api/tasks/"+id+"/"+action,body);document.getElementById("manage-status").textContent="已"+action+"，刷新中…";setTimeout(()=>location.reload(),600);}catch(e){document.getElementById("manage-status").textContent="失败："+e.message;}}
async function batchManage(action){const ids=[...document.querySelectorAll(".task-check:checked")].map(c=>c.value);const st=document.getElementById("manage-status");if(action!=="cleanup_terminal"&&!ids.length){st.textContent="先勾选任务";return;}if(action==="delete"&&!confirm("确定删除选中的 "+ids.length+" 个任务？非终态会先取消再删除，不可恢复。"))return;if(action==="cleanup_terminal"&&!confirm("确定清理全部已完成/失败/已取消任务？不可恢复。"))return;try{const d=await postJson("/api/tasks/batch",{action,ids,assigned_worker:document.getElementById("batch-target").value});const reasons=(d.skipped_reasons||[]).map(x=>x.id.slice(0,8)+": "+x.reason).join("；");st.textContent="完成 "+d.done.length+"，跳过 "+d.skipped.length+((d.remaining_count||0)?"，剩余未处理 "+d.remaining_count+"（再点一次继续）":"")+(reasons?"（"+reasons+"）":"")+"，刷新中…";setTimeout(()=>location.reload(),d.skipped.length?2500:600);}catch(e){st.textContent="失败："+e.message;}}
let pastedArtifacts=[];document.getElementById("task-prompt").addEventListener("paste",async e=>{const items=[...(e.clipboardData?.items||[])].filter(i=>i.type.startsWith("image/"));if(!items.length)return;e.preventDefault();const target=document.getElementById("task-target").value;for(const it of items){const f=it.getAsFile();if(!f)continue;const name=f.name&&f.name!=="image.png"?f.name:"paste-"+Date.now()+".png";document.getElementById("paste-list").textContent="粘贴上传中："+name;try{const up=await fetch("/api/files?name="+encodeURIComponent(name)+"&to="+encodeURIComponent(target||"all"),{method:"POST",headers:{"content-type":f.type||"image/png"},body:f});const uj=await up.json().catch(()=>({}));if(!up.ok)throw new Error(uj.error||up.status);pastedArtifacts.push({name,url:(uj.file&&uj.file.id)||uj.id});document.getElementById("paste-list").textContent="已粘贴上传 "+pastedArtifacts.length+" 张图（派活时带上）";}catch(err){document.getElementById("paste-list").textContent="粘贴上传失败："+err.message;}}});
async function dispatchTask(){const title=document.getElementById("task-title").value.trim();const prompt=document.getElementById("task-prompt").value.trim();const target=document.getElementById("task-target").value;const priority=Number(document.getElementById("task-priority").value);if(!title||!prompt){document.getElementById("task-status").textContent="标题和内容都要填";return;}const body={title,prompt,priority,context:"主人看板派活",acceptance:"回报结果"};if(target)body.assigned_worker=target;const files=document.getElementById("task-file").files;if(pastedArtifacts.length)body.artifacts=[...pastedArtifacts];if(files.length){body.artifacts=body.artifacts||[];for(const f of files){const up=await fetch("/api/files?name="+encodeURIComponent(f.name)+"&to="+encodeURIComponent(target||"all"),{method:"POST",headers:{"content-type":f.type||"application/octet-stream"},body:f});const uj=await up.json().catch(()=>({}));if(!up.ok)throw new Error("附件上传失败："+(uj.error||up.status));body.artifacts.push({name:f.name,url:(uj.file&&uj.file.id)||uj.id});}}try{const d=await postJson("/api/tasks",body);pastedArtifacts=[];document.getElementById("paste-list").textContent="粘贴图片即上传中枢附件";document.getElementById("task-status").textContent="已派活 "+(d.task?.id||"").slice(0,8);}catch(e){document.getElementById("task-status").textContent="派活失败："+e.message;}}
async function saveConcurrency(name){const inp=document.getElementById("conc-"+name);const st=document.getElementById("conc-status-"+name);let v=Number(inp.value);if(!Number.isInteger(v)||v<5||v>32){st.textContent="填5到32的整数";return;}try{const d=await postJson("/api/workers",{worker:name,max_concurrency:v});const r=await fetch("/api/workers");const j=await r.json();const back=(j.workers||[]).find(w=>w.name===name);const eff=back?back.max_concurrency:d.max_concurrency;inp.value=eff;st.textContent="已保存，读回 "+eff+" 个任务";}catch(e){st.textContent="保存失败："+e.message;}}
async function saveRename(name){const inp=document.getElementById("rename-"+name);const st=document.getElementById("rename-status-"+name);try{const d=await postJson("/api/workers/rename",{worker:name,display_name:inp.value});st.textContent="已改名："+d.display_name;}catch(e){st.textContent="改名失败："+e.message;}}
async function exportMarkdown(){let md=document.getElementById("summary").textContent;const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([md],{type:"text/markdown;charset=utf-8"}));a.download="muse-summary-report.md";a.click();}
let enrollExpiresAt=0,enrollTimer=null;
function escHtml(x){return String(x??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function enrollCountdown(){const el=document.getElementById("enroll-countdown");if(!el)return;const left=Math.max(0,Math.round(enrollExpiresAt-Date.now()/1000));el.textContent=left>0?("剩余 "+Math.floor(left/60)+" 分 "+(left%60)+" 秒，过期作废"):"已过期，请重新生成";if(left<=0&&enrollTimer){clearInterval(enrollTimer);enrollTimer=null;}}
function curLang(){try{return localStorage.getItem("hub-lang")==="en"?"en":"zh";}catch(e){return "zh";}}function quotaLabel(w){const en=curLang()==="en";const tier=w.tier||"unknown";if(w.quota==null||tier==="unknown")return en?"Unknown (not reported)":"未知（待上报）";const names=en?{high:"high",low:"low",exhausted:"exhausted"}:{high:"充足",low:"偏低",exhausted:"已用完"};return w.quota+"% ("+(names[tier]||tier)+")";}
async function loadMembers(){const box=document.getElementById("enroll-list");if(!box)return;try{const [r1,r2]=await Promise.all([fetch("/api/enroll/status"),fetch("/api/workers")]);const d=await r1.json();if(!r1.ok)throw new Error(d.error||r1.status);const wk=((await r2.json()).workers)||[];const byName={};wk.forEach(w=>byName[w.name]=w);const enr=d.enrolled||[];const seen=new Set(enr.map(w=>w.worker));const rows=enr.map(w=>{const live=byName[w.worker]||{};return {name:w.worker,enrolled:true,online:!!live.online,presence:live.presence,busy:!!live.busy,offline_seconds:live.offline_seconds,caps:(live.capabilities||w.capabilities||[]),mc:live.max_concurrency||w.max_concurrency,done:live.tasks_done??"-",prio:live.dispatch_priority||0,quota:live.weekly_free_quota_percent,tier:live.quota_tier,enrolled_at:w.enrolled_at,last_seen:live.last_seen,version:live.version,outdated:live.outdated};}).concat(wk.filter(w=>!seen.has(w.name)).map(w=>({name:w.name,enrolled:false,online:!!w.online,presence:w.presence,busy:!!w.busy,offline_seconds:w.offline_seconds,caps:w.capabilities||[],mc:w.max_concurrency,done:w.tasks_done??"-",prio:w.dispatch_priority||0,quota:w.weekly_free_quota_percent,tier:w.quota_tier,enrolled_at:null,last_seen:w.last_seen,version:w.version,outdated:w.outdated})));
const fmt=t=>t?escHtml(new Date(t*1000).toLocaleString()):"-";
const pend=(d.codes||[]).filter(c=>c.state==="pending");const pre=(d.preauth||[]).filter(c=>c.state==="pending");
box.innerHTML=(rows.length?'<div class=table-wrap><table class="data members-table"><thead><tr><th>成员<th>状态<th>能力<th>并发<th><span data-zh="优先级" data-en="Priority">优先级</span><th><span data-zh="免费额度" data-en="Free quota">免费额度</span><th><span data-zh="已完成" data-en="Done">已完成</span><th>入驻 / 最后在线<th>操作</thead><tbody>'+rows.map(w=>'<tr><td class=m-name><span class="badge badge-blue">'+escHtml(w.name)+'</span> <span class=muted>v'+escHtml(w.version||"?")+(w.outdated?" 落后":"")+'</span>'+(w.enrolled?"":' <span class=muted>环境令牌</span>')+'</td><td class=m-status>'+(w.online?'<span class="badge badge-green">在线</span>':w.presence==="busy"?'<span class="badge badge-amber">🟡 忙碌无心跳 '+Math.floor((w.offline_seconds||0)/60)+'分钟</span>':w.presence==="alert"?'<span class="badge badge-red">🔴 离线告警 '+Math.floor((w.offline_seconds||0)/60)+'分钟</span>':'<span class="badge badge-gray">离线</span>')+'</td><td class=m-caps><span class=m-label data-zh="能力 " data-en="Caps "></span>'+escHtml((w.caps||[]).join(",")||"-")+'</td><td class=m-mc><span class=m-label data-zh="并发 " data-en="Concurrency "></span>'+escHtml(w.mc??"-")+'</td><td class=m-prio><span class=m-label data-zh="优先级 " data-en="Priority "></span><input type=number min=-1000 max=1000 value='+escHtml(w.prio||0)+' id="prio-'+escHtml(w.name)+'" style="width:64px" title="越大越优先，0=未指定随机"> <button class="btn btn-sm" data-act="prio" data-name="'+escHtml(w.name)+'">保存</button></td><td class=m-quota><span class=m-label data-zh="免费额度 " data-en="Free quota "></span>'+escHtml(quotaLabel(w))+'</td><td class=m-done><span class=m-label data-zh="已完成 " data-en="Done "></span>'+escHtml(w.done)+'</td><td class="muted m-time">'+fmt(w.enrolled_at)+' / '+fmt(w.last_seen)+'</td><td class=m-ops><button class="btn btn-sm" data-act="repreauth" data-name="'+escHtml(w.name)+'">重新预授权</button> '+(w.enrolled?'<button class="btn btn-sm" data-act="revoke" data-name="'+escHtml(w.name)+'">撤销令牌</button> ':"")+'<button class="btn btn-sm" data-act="delete" data-name="'+escHtml(w.name)+'">删除成员</button> <a class="btn btn-sm" href="#concurrency">并发/改名</a></td></tr>').join("")+'</tbody></table></div>':'<p class=muted>暂无成员，去「添加新 Muse」生成第一条添加命令</p>')
+(pre.length?pre.map(c=>'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:6px 0;max-width:100%"><span class="badge badge-amber">'+escHtml(c.worker)+'</span><span class=muted>预授权待领取，'+escHtml(new Date(c.expires_at*1000).toLocaleString())+' 过期</span><button class="btn btn-sm" data-act="revoke-preauth" data-name="'+escHtml(c.worker)+'">撤销窗口</button></div>').join(""):"")
+(pend.length?pend.map(c=>'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:6px 0;max-width:100%"><span class="badge badge-amber">'+escHtml(c.worker)+'</span><span class=muted>配对码待兑换，'+escHtml(new Date(c.expires_at*1000).toLocaleString())+' 过期</span></div>').join(""):"");applyLang(curLang());}catch(e){box.innerHTML='<p class=muted>成员列表读取失败：'+escHtml(e.message)+'</p>';}}
async function loadEnrollStatus(){return loadMembers();}
document.addEventListener("click",e=>{const b=e.target.closest("[data-act]");if(!b)return;const n=b.dataset.name;if(b.dataset.act==="prio")savePriority(n);else if(b.dataset.act==="repreauth")rePreauthMember(n);else if(b.dataset.act==="revoke")revokeMember(n);else if(b.dataset.act==="delete")deleteMember(n);else if(b.dataset.act==="revoke-preauth")revokePreauth(n);});
async function savePriority(w){const st=document.getElementById("members-status");const v=Number(document.getElementById("prio-"+w).value);if(!Number.isInteger(v)||v<-1000||v>1000){if(st)st.textContent="优先级填 -1000..1000 整数（越大越优先，0=随机）";return;}try{await postJson("/api/workers/priority",{worker:w,priority:v});if(st)st.textContent="已设 "+w+" 优先级 "+v+(v===0?"（未指定，同档随机）":"");loadMembers();}catch(e){if(st)st.textContent="保存优先级失败："+e.message;}}
async function revokeMember(w){if(!confirm("撤销 "+w+" 的入驻令牌？撤销后它立即 401，须重新预授权领取。"))return;const st=document.getElementById("members-status");try{const d=await postJson("/api/enroll/revoke",{worker:w});if(st)st.textContent=d.revoked?("已撤销 "+w+" 入驻令牌"):("无入驻令牌可撤销："+w);loadMembers();}catch(e){if(st)st.textContent="撤销失败："+e.message;}}
async function deleteMember(w){if(!confirm("删除成员 "+w+"？入驻令牌撤销、成员卡（改名/优先级/额度/计数）一并删除，从成员表移除。任务与历史保留。环境令牌成员下次心跳还会回来。"))return;const st=document.getElementById("members-status");try{const d=await postJson("/api/workers/delete",{worker:w});if(st)st.textContent="已删除成员 "+w+(d.env_token_still_valid?"（环境令牌仍有效，它下次心跳会重新出现）":"");loadMembers();}catch(e){if(st)st.textContent="删除失败："+e.message;}}
function rePreauthMember(w){document.getElementById("enroll-worker").value=w;document.getElementById("enroll-claim").checked=true;document.getElementById("enroll-pairing").checked=false;location.hash="#add-member";createSwitchPackage();}
async function revokePreauth(w){try{await postJson("/api/enroll/preauthorize/revoke",{worker:w});loadEnrollStatus();}catch(e){}}
async function pushClientConfig(){const st=document.getElementById("cc-status");try{const d=await postJson("/api/client-config",{hub_url:document.getElementById("cc-hub").value.trim(),poll_seconds:Number(document.getElementById("cc-poll").value)||60,migrate:true});st.textContent="已下发 v"+d.version+" "+d.hub_url;}catch(e){st.textContent="下发失败："+e.message;}}
async function createSwitchPackage(){const worker=document.getElementById("enroll-worker").value.trim();const st=document.getElementById("enroll-status");if(!worker){st.textContent="先填 worker 名";return;}const body={worker,mode:(document.getElementById("enroll-claim")||{}).checked?"claim":(document.getElementById("enroll-pairing")||{}).checked?"pairing":"host",hub_url:document.getElementById("enroll-hub").value.trim(),ttl_minutes:Number(document.getElementById("enroll-ttl").value)||30,max_concurrency:Number(document.getElementById("enroll-mc").value)||5};const caps=document.getElementById("enroll-caps").value.trim();if(caps)body.capabilities=caps.split(",").map(x=>x.trim()).filter(Boolean);try{const d=await postJson("/api/enroll/switch-package",body);document.getElementById("enroll-code").textContent=d.code||(d.mode==="claim"?"预授权领取":"只换 host，无配对码");document.getElementById("enroll-code-box").style.display="flex";document.getElementById("enroll-prompt").value=d.prompt;document.getElementById("enroll-prompt-box").style.display="block";enrollExpiresAt=d.expires_at;enrollCountdown();if(enrollTimer)clearInterval(enrollTimer);enrollTimer=setInterval(enrollCountdown,1000);st.textContent="一键切换包已生成，复制提示词发给 "+d.worker+" 粘贴执行";loadEnrollStatus();}catch(e){st.textContent="生成失败："+e.message;}}
async function batchAddMembers(){const st=document.getElementById("enroll-status");const start=Number(document.getElementById("batch-start").value)||1;let count=Number(document.getElementById("batch-count").value)||0;if(!Number.isInteger(start)||start<1||start>999){st.textContent="起始编号填 1-999 整数";return;}if(!Number.isInteger(count)||count<1||count>20){st.textContent="数量填 1-20 整数";return;}const hub=document.getElementById("enroll-hub").value.trim();const ttl=Number(document.getElementById("enroll-ttl").value)||30;const mc=Number(document.getElementById("enroll-mc").value)||5;const caps=document.getElementById("enroll-caps").value.trim();const lines=[];st.textContent="批量生成中…";for(let i=0;i<count;i++){const name="muse-"+(start+i);const body={worker:name,mode:"claim",hub_url:hub,ttl_minutes:ttl,max_concurrency:mc};if(caps)body.capabilities=caps.split(",").map(x=>x.trim()).filter(Boolean);try{const d=await postJson("/api/enroll/switch-package",body);lines.push("【"+name+"】\\n"+d.command);}catch(e){lines.push("【"+name+"】生成失败："+e.message);}}document.getElementById("enroll-prompt").value=lines.join("\\n\\n");document.getElementById("enroll-prompt-box").style.display="block";document.getElementById("enroll-code-box").style.display="none";st.textContent="已生成 "+count+" 条快速添加命令（预授权 "+ttl+" 分钟内有效），逐条发给对应 Muse 或一键复制全部";loadMembers();}
async function copyEnrollPrompt(){const st=document.getElementById("enroll-status");try{await navigator.clipboard.writeText(document.getElementById("enroll-prompt").value);st.textContent="一键切换提示词已复制";}catch(e){document.getElementById("enroll-prompt").select();st.textContent="复制失败，已选中提示词请手动复制";}}
async function copyEnrollCode(){const code=document.getElementById("enroll-code").textContent;const st=document.getElementById("enroll-status");try{await navigator.clipboard.writeText(code);st.textContent="配对码已复制";}catch(e){st.textContent="复制失败，请手动抄写："+code;}}
async function loadAuth(){const box=document.getElementById("auth-list");if(!box)return;try{const r=await fetch("/api/auth-requests");const d=await r.json();const pend=d.pending||[];box.innerHTML=pend.length?pend.map(x=>'<div>'+escHtml(x.site)+' · '+escHtml((x.workers||[]).join(","))+' · 任务 '+escHtml((x.task_ids||[]).join(","))+'</div>').join(""):'<p class=muted>暂无待批授权。已沉淀站点：'+escHtml((d.approved_sites||[]).join(", "))+'</p>';}catch(e){box.innerHTML='<p class=muted>授权清单读取失败</p>';}}
async function approveAllAuth(){await postJson("/api/auth-requests/approve",{all_pending:true});loadAuth();}
async function loadLocks(){const box=document.getElementById("locks-list");if(!box)return;try{const r=await fetch("/api/locks");const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);const locks=d.locks||[];box.innerHTML=locks.length?'<div class=table-wrap><table class=data><thead><tr><th>资源<th>占用者<th>关联任务<th>占用自<th>过期<th>操作</thead><tbody>'+locks.map(l=>'<tr><td>'+escHtml(l.resource)+'<td>'+escHtml(l.worker)+'<td>'+(l.task_id?'<a href="/task/'+encodeURIComponent(l.task_id)+'">'+escHtml(l.task_id.slice(0,8))+'</a>':"-")+'<td>'+escHtml(new Date(l.claimed_at*1000).toLocaleString())+'<td>'+escHtml(new Date(l.expires_at*1000).toLocaleString())+'<td><button class="btn btn-sm" data-lock-release="'+escHtml(l.resource)+'" data-lock-worker="'+escHtml(l.worker)+'">强制释放</button></tr>').join("")+"</tbody></table></div>":'<p class=muted>暂无资源占用。成员编辑同一文件/资源前先 POST /api/locks/claim 占锁，冲突会回报占用者。</p>';box.querySelectorAll("[data-lock-release]").forEach(b=>b.addEventListener("click",()=>forceReleaseLock(b.dataset.lockRelease,b.dataset.lockWorker)));}catch(e){box.innerHTML='<p class=muted>占用表读取失败：'+escHtml(e.message)+"</p>";}}
async function forceReleaseLock(resource,worker){if(!confirm("强制释放 "+resource+"（占用者 "+worker+"）？"))return;try{await postJson("/api/locks/release",{resource,worker});loadLocks();loadAuth();}catch(e){alert("释放失败："+e.message);}}
async function loadDag(){const box=document.getElementById("dag-box");if(!box)return;try{const r=await fetch("/api/tasks?include_terminal=1&limit=500");const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);const tasks=d.tasks||[];const byId={};tasks.forEach(t=>byId[t.id]=t);const edges=[];tasks.forEach(t=>(t.depends_on||[]).forEach(dep=>{if(byId[dep])edges.push([dep,t.id]);}));if(!tasks.length){box.innerHTML='<p class=muted>暂无任务。</p>';return;}const dagNote=edges.length?"":'<p class=muted>暂无依赖关系，下图为当前任务孤立节点。派活时填 depends_on（上游任务 id）即可连边：上游完成下游才可领取。</p>';const involved=new Set();edges.forEach(e=>{involved.add(e[0]);involved.add(e[1]);});tasks.forEach(t=>{if(!["done","failed","canceled"].includes(t.status))involved.add(t.id);});if(!involved.size)tasks.slice(0,20).forEach(t=>involved.add(t.id));const depth={};const calc=(id,seen)=>{if(depth[id]!=null)return depth[id];if(seen.has(id))return 0;seen.add(id);const deps=(byId[id].depends_on||[]).filter(x=>byId[x]);depth[id]=deps.length?Math.max(...deps.map(x=>calc(x,seen)))+1:0;return depth[id];};[...involved].forEach(id=>calc(id,new Set()));const cols={};[...involved].forEach(id=>{(cols[depth[id]]=cols[depth[id]]||[]).push(id);});const W=220,H=66,GX=70,GY=18;const maxCol=Math.max(...Object.keys(cols).map(Number));const maxRow=Math.max(...Object.values(cols).map(c=>c.length));const pos={};Object.entries(cols).forEach(([c,ids])=>ids.forEach((id,i)=>pos[id]={x:10+Number(c)*(W+GX),y:10+i*(H+GY)}));const color={done:"#16a34a",running:"#2563eb",pending:"#d97706",failed:"#dc2626",canceled:"#6b7280",input_required:"#9333ea"};let svg='<svg width="'+(20+(maxCol+1)*W+maxCol*GX)+'" height="'+(20+maxRow*H+(maxRow-1)*GY)+'" role=img>';edges.forEach(([a,b])=>{const p=pos[a],q=pos[b];svg+='<line x1="'+(p.x+W)+'" y1="'+(p.y+H/2)+'" x2="'+q.x+'" y2="'+(q.y+H/2)+'" stroke="#9ca3af" stroke-width="1.5" marker-end="url(#dag-arrow)"/>';});svg+='<defs><marker id=dag-arrow markerWidth=8 markerHeight=8 refX=7 refY=3 orient=auto><path d="M0,0 L7,3 L0,6" fill="#9ca3af"/></marker></defs>';[...involved].forEach(id=>{const t=byId[id],p=pos[id],c=color[t.status]||"#6b7280";const raw=String(t.title||id);const line1=raw.slice(0,15);const line2=raw.length>15?raw.slice(15,29)+(raw.length>29?"…":""):"";svg+='<a href="/task/'+encodeURIComponent(id)+'"><g><rect x='+p.x+' y='+p.y+' width='+W+' height='+H+' rx=10 fill="none" stroke="'+c+'" stroke-width="2"/><title>'+escHtml(raw)+'</title><text x='+(p.x+10)+' y='+(p.y+20)+' font-size=13 fill="currentColor">'+escHtml(line1)+'</text>'+(line2?'<text x='+(p.x+10)+' y='+(p.y+38)+' font-size=13 fill="currentColor">'+escHtml(line2)+'</text>':"")+'<text x='+(p.x+10)+' y='+(p.y+57)+' font-size=11 fill="'+c+'">'+escHtml(t.status)+(t.claimed_by?" · "+escHtml(t.claimed_by):"")+'</text></g></a>';});box.innerHTML=dagNote+'<div style="overflow-x:auto;max-width:100%">'+svg+"</svg></div>";}catch(e){box.innerHTML='<p class=muted>依赖图读取失败：'+escHtml(e.message)+"</p>";}}
let actLastSeq=0,actPolling=false;
const ACT_LABEL={task_created:"派活",task_claimed:"领取",task_done:"完成",task_failed:"失败",task_canceled:"取消",enroll_claimed:"成员入驻",enroll_revoked:"撤销令牌",worker_deleted:"删除成员",secret_pubkey_registered:"登记公钥",secret_sent:"发加密包",secret_fetched:"取加密包",secret_revoked:"撤销加密包",worker_registered:"成员注册",input_required:"待确认",task_requeued:"回收重派",lock_claimed:"占锁",lock_released:"放锁",lock_conflict:"锁冲突",schedule_dispatched:"定时派活",worker_priority_set:"设优先级"};
async function pollActivity(){const box=document.getElementById("activity-list");if(!box||actPolling||document.hidden)return;actPolling=true;try{const r=await fetch("/api/events?since="+actLastSeq+"&limit=100");const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);const evs=(d.events||[]).filter(e=>e.seq>actLastSeq);if(evs.length){const empty=document.getElementById("activity-empty");if(empty)empty.remove();box.insertAdjacentHTML("beforeend",evs.map(e=>'<div style="display:flex;flex-wrap:wrap;gap:8px;padding:5px 0;border-bottom:1px solid var(--border)"><span class=muted>'+escHtml(new Date(e.ts*1000).toLocaleTimeString())+'</span><span class="badge badge-blue">'+escHtml(ACT_LABEL[e.type]||e.type)+'</span>'+(e.worker?'<span>'+escHtml(e.worker)+'</span>':"")+(e.task_id?'<a href="/task/'+encodeURIComponent(e.task_id)+'">'+escHtml(e.task_id.slice(0,8))+'</a>':"")+'<span class=muted>'+escHtml(String((e.detail&&e.detail.title)||(e.detail&&e.detail.resource)||"").slice(0,60))+"</span></div>").join(""));actLastSeq=Math.max(...evs.map(e=>e.seq));box.scrollTop=box.scrollHeight;}}catch(e){}actPolling=false;}
async function loadSchedules(){const box=document.getElementById("schedules-list");if(!box)return;try{const r=await fetch("/api/schedules");const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);const list=d.schedules||[];box.innerHTML=list.length?'<div class=table-wrap><table class=data><thead><tr><th>标题<th>周期<th>定向<th>下次<th>已派<th>操作</thead><tbody>'+list.map(s=>'<tr><td>'+escHtml(s.title)+'<td>每 '+s.interval_minutes+' 分钟<td>'+escHtml(s.assigned_worker||"公共池")+'<td>'+escHtml(new Date(s.next_run_at*1000).toLocaleString())+'<td>'+s.run_count+'<td><button class="btn btn-sm" data-sched-del="'+escHtml(s.id)+'">删除</button></tr>').join("")+"</tbody></table></div>":'<p class=muted>暂无定时派活。填标题/内容/周期分钟数创建，到点自动建任务（成员每 30 秒轮询，延迟约 30 秒内）。</p>';box.querySelectorAll("[data-sched-del]").forEach(b=>b.addEventListener("click",async()=>{if(!confirm("删除这个定时派活？"))return;await postJson("/api/schedules/delete",{id:b.dataset.schedDel});loadSchedules();}));}catch(e){box.innerHTML='<p class=muted>定时派活读取失败：'+escHtml(e.message)+"</p>";}}
async function createSchedule(){const st=document.getElementById("sched-status");const body={title:document.getElementById("sched-title").value.trim(),prompt:document.getElementById("sched-prompt").value.trim(),interval_minutes:Number(document.getElementById("sched-interval").value),assigned_worker:document.getElementById("sched-target").value.trim()};if(!body.title||!body.prompt||!Number.isInteger(body.interval_minutes)||body.interval_minutes<1){st.textContent="标题、内容、周期分钟数（≥1 整数）都要填";return;}try{await postJson("/api/schedules",body);st.textContent="定时派活已创建";loadSchedules();}catch(e){st.textContent="创建失败："+e.message;}}
loadLocks();loadDag();loadSchedules();pollActivity();setInterval(pollActivity,5000);document.addEventListener("visibilitychange",()=>{if(!document.hidden)pollActivity();});
loadEnrollStatus();
function applyLang(l){l=l==="en"?"en":"zh";document.documentElement.lang=l==="en"?"en":"zh-CN";document.querySelectorAll("[data-zh]").forEach(e=>{e.textContent=l==="en"?e.dataset.en:e.dataset.zh;});document.querySelectorAll("#lang-toggle,#lang-toggle-side").forEach(b=>b.textContent=l==="en"?"English":"中文");try{localStorage.setItem("hub-lang",l);}catch(e){}}
function toggleLang(){let cur="zh";try{cur=localStorage.getItem("hub-lang")||"zh";}catch(e){}applyLang(cur==="en"?"zh":"en");}
try{applyLang(localStorage.getItem("hub-lang")||"zh");}catch(e){}
function syncMenu(){const h=document.body.classList.contains("menu-open");const b=document.getElementById("menu-toggle");if(b)b.setAttribute("aria-expanded",h?"true":"false");}
function toggleMenu(){document.body.classList.toggle("menu-open");syncMenu();}
function closeMenu(){document.body.classList.remove("menu-open");syncMenu();}
syncMenu();
function syncTheme(){const d=document.documentElement.dataset.theme;const dark=d?d==="dark":matchMedia("(prefers-color-scheme: dark)").matches;const b=document.getElementById("theme-toggle");if(b)b.textContent=dark?"☀️":"🌙";}
function toggleTheme(){const d=document.documentElement.dataset.theme;const dark=d?d==="dark":matchMedia("(prefers-color-scheme: dark)").matches;const next=dark?"light":"dark";document.documentElement.dataset.theme=next;try{localStorage.setItem("hub-theme",next);}catch(e){}syncTheme();}syncTheme();
function showPage(){let id=(location.hash||"#tasks").slice(1);const map={dispatch:"page-dispatch",enroll:"add-member"};let el=document.getElementById(map[id]||id);if(!el||!el.classList.contains("page")){id="tasks";el=document.getElementById("tasks");}document.querySelectorAll(".page").forEach(e=>e.classList.toggle("on",e===el));document.querySelectorAll(".sidebar a[data-page]").forEach(a=>a.classList.toggle("on",a.dataset.page===id));if(id==="settings")loadSettings();if(id==="chat"){const wx=document.querySelector(".wx");if(wx)requestAnimationFrame(()=>{wx.scrollTop=wx.scrollHeight;});}}
document.querySelectorAll("a.stat[data-filter]").forEach(a=>a.addEventListener("click",()=>{const st=a.dataset.filter;const was=a.classList.contains("on");document.querySelectorAll("a.stat[data-filter]").forEach(x=>x.classList.remove("on"));if(!was)a.classList.add("on");setTimeout(()=>{document.querySelectorAll("#tasks [data-status],#results [data-status]").forEach(e=>{e.style.display=(!was&&e.dataset.status!==st)?"none":"";});},50);}));
document.querySelectorAll(".sidebar a[data-page]").forEach(a=>a.addEventListener("click",()=>{if(innerWidth>900)return;closeMenu();}));
addEventListener("hashchange",showPage);showPage();
let chatSeen=new Set(),chatLastTs=0,chatPolling=false;
function chatInit(){const wx=document.getElementById("chat-wx");if(!wx)return;chatLastTs=Number(wx.dataset.lastTs||0);wx.querySelectorAll("[data-mid]").forEach(e=>chatSeen.add(e.dataset.mid));}
function chatNearBottom(wx){return wx.scrollHeight-wx.scrollTop-wx.clientHeight<120;}
function chatScrollBottom(){const wx=document.getElementById("chat-wx");if(wx)wx.scrollTop=wx.scrollHeight;const tip=document.getElementById("chat-new-tip");if(tip)tip.style.display="none";}
function chatAvatarClass(n){let h=0;const s=String(n||"?");for(let i=0;i<s.length;i++)h=(h*31+s.charCodeAt(i))>>>0;return "av"+(h%6);}
const CHAT_NAMES={owner:"主人","muse-main":"老大","muse-2":"老二","muse-3":"老三","muse-4":"老四","muse-5":"老五",system:"系统",all:"全体"};
function chatName(n){return CHAT_NAMES[n]||n||"?";}
function chatBubble(m){const me=m.from==="owner";const from=m.from_display||chatName(m.from);const dest=String(m.to||"").startsWith("thread:")?"群聊":(m.to_display||((m.recipients||[]).filter(r=>r!=="all").map(chatName).join("、"))||chatName(m.to));const files=(m.files||[]).map(f=>{const img=/^image\\//.test(f.content_type||"")||/\\.(png|jpe?g|gif|webp)$/i.test(f.name||"");const vid=/^video\\//.test(f.content_type||"")||/\\.(mp4|webm|mov|m4v|ogv)$/i.test(f.name||"");return (img?'<a href="/api/files/'+escHtml(f.id)+'" target=_blank rel=noopener><img class=wx-img loading=lazy decoding=async src="/api/files/'+escHtml(f.id)+'" alt="'+escHtml(f.name)+'"></a>':vid?'<video class=wx-video controls preload=none playsinline src="/api/files/'+escHtml(f.id)+'?inline=1"></video>':"")+'<div class=file><a href="/api/files/'+escHtml(f.id)+'">'+escHtml(f.name)+'</a> ('+escHtml(f.size)+'B, sha256:'+escHtml(String(f.sha256||"").slice(0,12))+'…)</div>';}).join("");const mention=escHtml(m.text||"").replace(/@(老大|老二|老三|老四|老五|muse-main|muse-[2-5])/g,"<b>@$1</b>");const av=escHtml(String(from).slice(-1).toUpperCase());return '<div class="wx-row'+(me?" me":"")+'" data-mid="'+escHtml(m.id)+'" data-from="'+escHtml(m.from||"")+'" title="点此回复'+escHtml(from)+'"><div class="wx-av '+chatAvatarClass(m.from)+'">'+av+'</div><div class=wx-main><div class=wx-name>'+escHtml(from)+' <span class=muted>→ '+escHtml(dest)+'</span></div><div class=wx-bubble>'+mention+files+'</div></div></div>';}
async function pollChat(){const wx=document.getElementById("chat-wx");if(!wx||chatPolling||document.hidden)return;chatPolling=true;try{const r=await fetch("/api/chat/messages?since="+encodeURIComponent(Math.max(0,chatLastTs-2)));if(!r.ok)return;const d=await r.json();const fresh=(d.messages||[]).filter(m=>m.id&&!chatSeen.has(m.id));if(fresh.length){const near=chatNearBottom(wx);const empty=document.getElementById("chat-empty");if(empty)empty.remove();fresh.forEach(m=>{chatSeen.add(m.id);if(m.from==="system"){const s=document.createElement("div");s.className="wx-sys";s.dataset.mid=m.id;s.textContent=m.text||"";wx.appendChild(s);}else{wx.insertAdjacentHTML("beforeend",chatBubble(m));}if((m.ts||0)>chatLastTs)chatLastTs=m.ts;});if(near)chatScrollBottom();else{const tip=document.getElementById("chat-new-tip");if(tip)tip.style.display="";}}}catch(e){}finally{chatPolling=false;}}
chatInit();initChatTo();setInterval(pollChat,5000);document.addEventListener("visibilitychange",()=>{if(!document.hidden)pollChat();});
</script>"""


def render_board(*, version, tasks, counts, workers, worker_names,
                 events, messages, threads, summary_md, base_path=""):
    """tasks/workers/events/messages are plain dicts (API shape)."""
    by_name = {w["name"]: w for w in workers}

    def name_of(n):
        w = by_name.get(n)
        if w and w.get("display_name"):
            return w["display_name"]
        return display_name(n)

    def art(t):
        out = []
        for a in t.get("artifacts") or []:
            url = str(a.get("url") or "")
            if url.startswith(("http://", "https://")):
                out.append(f'<a href="{esc(url)}">{esc(a.get("name"))}</a>')
            else:
                out.append(esc(a.get("name")))
        return " ".join(out)

    active = [t for t in tasks
               if t["status"] not in ("done", "failed", "canceled")]
    terminal = sorted(
        (t for t in tasks
         if t["status"] in ("done", "failed", "canceled")),
        key=lambda t: -(t.get("updated_at") or 0))[:50]

    rows = []
    for t in active:
        search = esc((t["title"] + " " + t["status"] + " "
                      + (t.get("claimed_by") or "") + " "
                      + (t.get("assigned_worker") or "")).lower())
        result = str(t.get("result") or t.get("error") or "")[:120]
        worker_cell = (f'<span class="badge badge-gray">'
                       f'{esc(name_of(t["claimed_by"]))}</span>'
                       if t.get("claimed_by")
                       else '<span class=muted>—</span>')
        approve = (f'<button class="btn btn-sm" onclick="manageTask'
                   f'(\'{esc(t["id"])}\',\'approve\')">放行</button>'
                   if t["status"] == "input_required" else "")
        rows.append(
            f'<tr data-status={t["status"]} data-search="{search}">'
            f'<td class=task-check-cell><input type=checkbox '
            f'class=task-check value={esc(t["id"])}></td>'
            f'<td class=task-main><a class=task-title '
            f'href="/task/{esc(t["id"])}" title="{esc(t["title"])}">'
            f'{esc(t["title"])}</a>'
            f'<div class=task-actions>'
            f'<button class="btn btn-sm" onclick="manageTask'
            f'(\'{esc(t["id"])}\',\'cancel\')">取消</button>'
            f'<button class="btn btn-sm" onclick="manageTask'
            f'(\'{esc(t["id"])}\',\'retry\')">重试</button>{approve}'
            f'<button class="btn btn-sm" onclick="manageTask'
            f'(\'{esc(t["id"])}\',\'reassign\')">改派</button></div></td>'
            f'<td class=task-status><span class="badge '
            f'{status_badge(t["status"])}">'
            f'{status_label(t["status"])}</span></td>'
            f'<td class=task-worker>{worker_cell}</td>'
            f'<td class=task-result>'
            f'{" ".join(x for x in (esc(result), art(t)) if x)}</td></tr>')

    task_by_id = {t["id"]: t for t in tasks}
    ev_rows = []
    for e in reversed(events[-100:]):
        et = task_by_id.get(e.get("task_id"))
        task_cell = (f'<a href="/task/{esc(e["task_id"])}">'
                     f'{esc(et["title"] if et else e["task_id"][:8])}</a>'
                     if e.get("task_id") else "—")
        ev_rows.append(
            f'<tr><td class=ev-seq>#{e["seq"]}</td>'
            f'<td class=ev-type>{esc(EVENT_LABELS.get(e.get("type"), e.get("type")))}</td>'
            f'<td class=ev-task>{task_cell}</td>'
            f'<td class=ev-worker>'
            f'{esc(name_of(e["worker"]) if e.get("worker") else "—")}'
            f'</td><td class="muted ev-detail">'
            f'{esc(format_event_detail(e.get("detail")))}'
            f'</td></tr>')

    thread_title = {t["id"]: t.get("title") or t["id"][:8]
                    for t in threads}
    tally = {}
    for m in messages:
        for f in m.get("files") or []:
            ext = str(f.get("name") or "").lower().rsplit(".", 1)[-1]
            kind = ("图片" if ext in ("png", "jpg", "jpeg", "gif", "webp")
                    else "txt" if ext == "txt"
                    else "zip" if ext == "zip" else "")
            if kind:
                tally.setdefault(m["from"],
                                 {"图片": 0, "txt": 0, "zip": 0})[kind] += 1

    def tally_cell(n):
        return (f'<td><span class=tally>{n}/20<span class=bar>'
                f'<i style="width:{min(100, n * 5)}%"></i></span>'
                f'</span></td>')

    tally_rows = "".join(
        f'<tr><td><span class="badge badge-blue">{esc(name_of(who))}'
        f'</span></td>' + tally_cell(c["图片"]) + tally_cell(c["txt"])
        + tally_cell(c["zip"]) + "</tr>"
        for who, c in sorted(tally.items()))

    chat_rows = []
    last_ts = 0
    for m in messages:
        out = ""
        if m.get("ts", 0) - last_ts > 300:
            when = time.strftime(
                "%Y/%m/%d %H:%M:%S",
                time.localtime(m.get("ts") or 0))
            out += f'<div class=wx-time>{esc(when)}</div>'
        last_ts = m.get("ts") or 0
        if m.get("from") == "system":
            chat_rows.append(
                out + f'<div class=wx-sys data-mid="{esc(m.get("id") or "")}">'
                f'{esc(m.get("text") or "")}</div>')
            continue
        me = m.get("from") == "owner"
        to = str(m.get("to") or "")
        recips = [r for r in (m.get("recipients") or [])
                  if r != "all"]
        dest = ("群聊「" + thread_title.get(m.get("thread_id"),
                str(m.get("thread_id") or "")[:8]) + "」"
                if to.startswith("thread:")
                else "、".join(name_of(r) for r in recips)
                if recips else name_of(to))
        def _file_html(f):
            name = str(f.get("name") or "")
            is_img = str(f.get("content_type") or "").startswith(
                "image/") or name.lower().rsplit(".", 1)[-1] in (
                    "png", "jpg", "jpeg", "gif", "webp")
            is_vid = str(f.get("content_type") or "").startswith(
                "video/") or name.lower().rsplit(".", 1)[-1] in (
                    "mp4", "webm", "mov", "m4v", "ogv")
            img = (f'<a href="/api/files/{esc(f["id"])}" '
                   f'target=_blank rel=noopener>'
                   f'<img class=wx-img loading=lazy decoding=async src="/api/files/{esc(f["id"])}" '
                   f'alt="{esc(name)}"></a>' if is_img else
                   f'<video class=wx-video controls preload=none '
                   f'playsinline src="/api/files/{esc(f["id"])}?inline=1">'
                   f'</video>' if is_vid else "")
            return (img + f'<div class=file>'
                    f'<a href="/api/files/{esc(f["id"])}">'
                    f'{esc(name)}</a> ({f.get("size")}B, sha256:'
                    f'{esc(str(f.get("sha256") or "")[:12])}…)</div>')
        files = "".join(_file_html(f) for f in m.get("files") or [])
        mention = re.sub(
            r"@(老大|老二|老三|老四|老五|muse-main|muse-[2-5])",
            r"<b>@\1</b>", esc(m.get("text") or ""))
        chat_rows.append(
            out + f'<div class="wx-row{" me" if me else ""}" '
            f'data-mid="{esc(m.get("id") or "")}" '
            f'data-from="{esc(m.get("from") or "")}" '
            f'title="点此回复{esc(name_of(m.get("from")))}">'
            f'<div class="wx-av {avatar_class(m.get("from"))}">'
            f'{esc(avatar_char(m.get("from")))}</div>'
            f'<div class=wx-main><div class=wx-name>'
            f'{esc(name_of(m.get("from")))} '
            f'<span class=muted>→ {esc(dest)}</span></div>'
            f'<div class=wx-bubble>{mention}{files}</div></div></div>')

    conc_rows = []
    for name in worker_names:
        w = by_name.get(name) or {}
        eff = w.get("max_concurrency") or 5
        eff = max(5, min(32, int(eff)))
        active_n = sum(1 for t in tasks
                       if t.get("claimed_by") == name
                       and t["status"] == "running")
        conc_rows.append(
            f'<tr><td class=conc-member><span class="badge badge-blue">'
            f'{esc(name_of(name))}</span> '
            f'<span class=muted>{esc(name)}</span><br>'
            f'<input type=text maxlength=32 '
            f'placeholder="改名（留空恢复默认）" '
            f'value="{esc(w.get("display_name") or "")}" '
            f'id="rename-{esc(name)}" style="width:11em"> '
            f'<button class="btn btn-sm" '
            f'onclick="saveRename(\'{esc(name)}\')">改名</button> '
            f'<span class=status id="rename-status-{esc(name)}">'
            f'</span></td>'
            f'<td class=conc-active>{active_n} 在跑</td>'
            f'<td class=conc-count><input type=number min=5 max=32 step=1 value={eff} '
            f'id="conc-{esc(name)}" style="width:5em"> 个任务</td>'
            f'<td class=conc-actions><button class="btn btn-sm btn-primary" '
            f'onclick="saveConcurrency(\'{esc(name)}\')">保存</button> '
            f'<span class=status id="conc-status-{esc(name)}">'
            f'</span></td></tr>')

    result_rows = []
    for t in terminal:
        body = str(t.get("result") or t.get("error") or "")
        result_rows.append(
            f'<details class=result-item data-status={t["status"]}>'
            f'<summary><a href="/task/{esc(t["id"])}">'
            f'{esc(t["title"])}</a> '
            f'<span class="badge {status_badge(t["status"])}">'
            f'{status_label(t["status"])}</span> '
            f'<span class=muted>'
            f'{esc(name_of(t["claimed_by"]) if t.get("claimed_by") else "")}'
            f'</span></summary>'
            f'<div class=result-body><pre>{esc(body)}</pre>{art(t)}'
            f'</div></details>')

    recip_opts = ('<option value="all">全体</option>' + "".join(
        f'<option value="{esc(w)}">{esc(name_of(w))}（{esc(w)}）</option>'
        for w in worker_names) + "".join(
        f'<option value="thread:{esc(t["id"])}">群聊「'
        f'{esc(t.get("title") or t["id"][:8])}」</option>'
        for t in threads))
    target_opts = ('<option value="">不限（谁先领谁做）</option>'
                   + "".join(
        f'<option value="{esc(w)}">{esc(name_of(w))}（{esc(w)}）</option>'
        for w in worker_names))
    _presence = {w["name"]: w.get("presence") for w in workers}
    _pres_label = {"online": ("🟢", "在线"), "busy": ("🟡", "忙碌"),
                   "alert": ("🔴", "离线"), "offline": ("🔴", "离线")}
    def _chip(w):
        dot, label = _pres_label.get(_presence.get(w),
                                     ("⚪", "未知"))
        return (f'<button type=button class=chip data-to="{esc(w)}" '
                f'title="{esc(name_of(w))}：{label}" '
                f'onclick="toggleChip(this)">{dot} '
                f'{esc(name_of(w))} '
                f'<small class=muted>{label}</small></button>')
    chips = ('<button type=button class=chip data-to=all '
             'title="发给全体成员（须主动点选）" '
             'onclick="toggleChip(this)">全体</button>'
             + "".join(_chip(w) for w in worker_names))
    stat_chips = "".join(
        f'<a class=stat href="#{"results" if k in ("done", "failed", "canceled") else "tasks"}" '
        f'data-filter={k} title="点击看{STATUS_ZH.get(k, k)}详情">'
        f'<b>{v}</b><span>{status_label(k)}</span></a>'
        for k, v in counts.items())

    html_out = f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover"><title>Muse Task Coordinator</title><style>{BOARD_CSS}</style><script>try{{var t=localStorage.getItem("hub-theme");if(t)document.documentElement.dataset.theme=t;}}catch(e){{}}</script><body class=has-topbar><header class=topbar><button id=menu-toggle class=icon-btn onclick="toggleMenu()" aria-expanded=true title="菜单 / Menu">☰</button><div class=logo><span class=logo-mark>M</span><span class=logo-text data-zh="Muse 中枢" data-en="Muse Hub">Muse 中枢</span><span class=logo-version>v{esc(version)}</span></div><div class=topbar-spacer></div><button id=lang-toggle class=icon-btn onclick="toggleLang()" title="切换语言 / Switch language">中文</button><button id=theme-toggle class=icon-btn onclick="toggleTheme()" title="深色模式 / Dark mode">🌙</button><a class=icon-btn href="https://github.com/jimu2000/muse-task-coordinator" target=_blank rel=noopener title="GitHub">{GITHUB_SVG}</a><a class=icon-btn href="#settings" title="设置 / Settings">⚙️</a><form method=post action=/logout><button class=icon-btn><span data-zh="退出" data-en="Log out">退出</span></button></form></header><div class=menu-mask onclick="closeMenu()"></div><aside class=sidebar><a href="#tasks" data-page=tasks><span class=nav-ico>📋</span><span class=nav-label data-zh="任务" data-en="Tasks">任务</span><span class=cnt>{len(active)}</span></a><a href="#results" data-page=results><span class=nav-ico>📦</span><span class=nav-label data-zh="结果/产物" data-en="Results">结果/产物</span><span class=cnt>{len(terminal)}</span></a><a href="#chat" data-page=chat><span class=nav-ico>💬</span><span class=nav-label data-zh="群聊" data-en="Group chat">群聊</span><span class=cnt>{len(messages)}</span></a><a href="#dispatch" data-page=dispatch><span class=nav-ico>🚀</span><span class=nav-label data-zh="派活" data-en="Dispatch">派活</span></a><a href="#events" data-page=events><span class=nav-ico>🧾</span><span class=nav-label data-zh="事件 Trace" data-en="Event trace">事件 Trace</span></a><a href="#concurrency" data-page=concurrency><span class=nav-ico>🎚️</span><span class=nav-label data-zh="并发设置" data-en="Concurrency">并发设置</span><span class=cnt>{len(worker_names)}</span></a><a href="#add-member" data-page=add-member><span class=nav-ico>➕</span><span class=nav-label data-zh="添加新 Muse" data-en="Add Muse">添加新 Muse</span></a><a href="#members" data-page=members><span class=nav-ico>👥</span><span class=nav-label data-zh="管理 Muse" data-en="Manage Muse">管理 Muse</span><span class=cnt>{len(worker_names)}</span></a><a href="#dag" data-page=dag><span class=nav-ico>🕸️</span><span class=nav-label data-zh="依赖图" data-en="Dependency graph">依赖图</span></a><a href="#activity" data-page=activity><span class=nav-ico>📡</span><span class=nav-label data-zh="活动" data-en="Activity">活动</span></a><a href="#tally" data-page=tally><span class=nav-ico>📊</span><span class=nav-label data-zh="压测" data-en="Stress tally">压测</span></a><a href="#settings" data-page=settings><span class=nav-ico>⚙️</span><span class=nav-label data-zh="设置" data-en="Settings">设置</span></a><div class=spacer></div><button id=lang-toggle-side class="btn side-lang" onclick="toggleLang()">中文</button><button class="btn side-export" onclick="exportMarkdown()"><span data-zh="导出汇总报告" data-en="Export report">导出汇总报告</span></button>{DEPLOY_BTN}</aside><main class=wrap><div class=stats>{stat_chips}</div><section class="card page" id=tasks><h1 class=card-title><span data-zh="任务看板" data-en="Tasks">任务看板</span></h1><div class=card-body><div class="row toolbar"><input id=task-search placeholder="搜索任务/状态/成员" oninput="filterTasks()"><button class="btn btn-sm" onclick="selectAllTasks()">全选</button><button class="btn btn-sm" onclick="invertTaskSelection()">反选</button><button class="btn btn-sm" onclick="clearTaskSelection()">清空</button><span class=status id=task-selected-count>已选 0</span><select id=batch-target><option value="">改派给…</option>{''.join(f'<option value="{esc(w)}">{esc(name_of(w))}</option>' for w in worker_names)}</select><button class="btn btn-sm" onclick="batchManage('cancel')">批量取消</button><button class="btn btn-sm" onclick="batchManage('approve')">批量放行</button><button class="btn btn-sm" onclick="batchManage('retry')">批量重试</button><button class="btn btn-sm" onclick="batchManage('reassign')">批量改派</button><button class="btn btn-sm" onclick="batchManage('delete')">批量删除</button><button class="btn btn-sm btn-wide" onclick="batchManage('cleanup_terminal')"><span data-zh="清理已完成/失败/已取消" data-en="Clean done/failed/canceled">清理已完成/失败/已取消</span></button><span class=status id=manage-status></span></div><div class=table-wrap><table class="data tasks-table"><thead><tr><th class=task-check-cell><input type=checkbox id=task-select-all onchange="toggleSelectAllTasks()" aria-label="全选"><th>任务/管理<th>状态<th>执行者<th>结果/产物</thead><tbody>{''.join(rows)}</tbody></table></div></div></section><section class="card page" id=results><h2 class=card-title><span data-zh="结果/产物" data-en="Results / artifacts">结果/产物</span>（最近 {len(terminal)} 条已结束任务，点标题看详情、展开看全文）</h2><div class=card-body>{''.join(result_rows) or '<p class=muted>暂无已结束任务</p>'}</div></section><section class="card page" id=tally><h2 class=card-title><span data-zh="压测统计" data-en="Stress tally">压测统计</span>（图片/txt/zip，各 /20）</h2><div class=card-body><div class=table-wrap><table class=data><thead><tr><th>发送者<th>图片<th>txt<th>zip</thead><tbody>{tally_rows}</tbody></table></div></div></section><section class="card page" id=chat><h2 class=card-title><span data-zh="群聊" data-en="Group chat">群聊</span>（最近 {len(messages)} 条）</h2><div class=card-body><div class=wx id=chat-wx data-last-ts="{max((m.get("ts") or 0 for m in messages), default=0)}">{''.join(chat_rows) or '<div class=wx-sys id=chat-empty>暂无消息</div>'}</div><button type=button id=chat-new-tip class="btn btn-sm" style="display:none" onclick="chatScrollBottom()">新消息 ↓</button><p class=muted>@老二 打开网页 https://example.com —— 自动派任务给老二打开并回传要点</p><div class=chat-bar><div class=chip-row>{chips}</div><div id=chat-pending class=chat-pending></div><div class=chat-input-row><button type=button class="btn chat-attach-btn" title="上传图片/文件（也可直接粘贴图片）" onclick="document.getElementById('chat-file').click()">📎</button><input type=file id=chat-file multiple hidden onchange="chatAddFiles(this.files)"><input id=chat-text placeholder="发消息…（可选全体/多选/单选成员，可粘贴图片）" onkeydown="if(event.key==='Enter')sendChatBar()"><button class="btn btn-primary" onclick="sendChatBar()">发送</button></div><span class=status id=chat-status></span></div></div></section><div class=page id=page-dispatch><div class=grid><section class=card><h2 class=card-title>发消息</h2><div class=card-body><div class=field><label for=msg-to>发给</label><select id=msg-to>{recip_opts}</select></div><div class=field><label for=msg-text>内容</label><input id=msg-text placeholder="给小弟的话…"></div><div class=row><button class="btn btn-primary" onclick="sendMsg()">发送</button><span class=status id=msg-status></span></div></div></section><section class=card><h2 class=card-title>派活指挥（派活即授权）</h2><div class=card-body><div class=field><label for=task-title>任务标题</label><input id=task-title placeholder="任务标题"></div><div class=row><div class=field><label for=task-target>定向小弟</label><select id=task-target>{target_opts}</select></div><div class=field><label for=task-priority>优先级</label><select id=task-priority><option value=500>普通</option><option value=900>急</option><option value=100>低</option></select></div></div><div class=field><label for=task-file>图片/附件（进中枢，详情可见）</label><input type=file id=task-file accept="image/*" multiple></div><div class=field><label for=task-prompt>任务内容</label><textarea id=task-prompt rows=4 placeholder="任务内容（写全背景、验收标准；可直接粘贴图片）"></textarea><div class=muted id=paste-list>粘贴图片即上传中枢附件</div></div><div class=row><button class="btn btn-primary" onclick="dispatchTask()">派活</button><span class=status id=task-status></span></div></div></section></div></div><section class="card page" id=concurrency><h2 class=card-title><span data-zh="并发设置" data-en="Concurrency">并发设置</span>（每人同时任务数量，默认5，下限5，上限32）</h2><div class=card-body><div class=table-wrap><table class="data conc-table"><thead><tr><th>小弟<th>当前<th>任务数量<th>操作</thead><tbody>{''.join(conc_rows)}</tbody></table></div><p class=muted>保存后立即生效：存量低于5自动按5，改大改小以保存值为准。</p></div></section><section class="card page" id=add-member><h2 class=card-title><span data-zh="添加新 Muse 成员" data-en="Add a new Muse member">添加新 Muse 成员</span>（一步到位：填名字生成一条命令，新 Muse 粘贴执行即入驻报到）</h2><div class=card-body><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;max-width:100%"><div class=field style="flex:1 1 160px;min-width:0"><label for=enroll-worker><span data-zh="新 Muse 名字" data-en="New Muse name">新 Muse 名字</span></label><input id=enroll-worker list=enroll-worker-list placeholder="如 muse-6" style="width:100%;box-sizing:border-box"><datalist id=enroll-worker-list>{''.join(f'<option value="{esc(w)}">' for w in worker_names)}</datalist></div><div class=field style="flex:0 1 110px;min-width:0"><label for=enroll-ttl><span data-zh="有效期（分钟）" data-en="Valid for (minutes)">有效期（分钟）</span></label><input id=enroll-ttl type=number min=1 max=1440 value=30 style="width:100%;box-sizing:border-box"></div><div class=field style="flex:0 1 110px;min-width:0"><label for=enroll-mc><span data-zh="并发上限" data-en="Max concurrency">并发上限</span></label><input id=enroll-mc type=number min=5 max=32 value=5 style="width:100%;box-sizing:border-box"></div><div class=field style="flex:1 1 180px;min-width:0"><label for=enroll-caps><span data-zh="能力上限（可选，逗号分隔）" data-en="Capability cap (optional, comma-separated)">能力上限（可选，逗号分隔）</span></label><input id=enroll-caps placeholder="留空不限 / blank = no cap" style="width:100%;box-sizing:border-box"></div><div class=field style="flex:1 1 220px;min-width:0"><label for=enroll-hub><span data-zh="中枢地址" data-en="Hub URL">中枢地址</span></label><input id=enroll-hub style="width:100%;box-sizing:border-box"></div><label class=muted><input type=checkbox id=enroll-claim checked> <span data-zh="预授权领取（推荐：一次性领取码添加/轮换令牌）" data-en="Preauthorized claim (recommended: one-time claim code add / rotate token)">预授权领取（推荐：一次性领取码添加/轮换令牌）</span></label><label class=muted><input type=checkbox id=enroll-pairing> <span data-zh="配对码备用" data-en="Pairing code fallback">配对码备用</span></label><button class="btn btn-primary" onclick="createSwitchPackage()"><span data-zh="生成添加命令" data-en="Generate add command">生成添加命令</span></button></div><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;max-width:100%;margin-top:14px"><div class=field style="flex:0 1 130px;min-width:0"><label for=batch-start><span data-zh="批量起始编号" data-en="Batch start number">批量起始编号</span></label><input id=batch-start type=number min=1 max=999 value=1 style="width:100%;box-sizing:border-box"></div><div class=field style="flex:0 1 130px;min-width:0"><label for=batch-count><span data-zh="数量（1-20）" data-en="Count (1-20)">数量（1-20）</span></label><input id=batch-count type=number min=1 max=20 value=3 style="width:100%;box-sizing:border-box"></div><button class=btn onclick="batchAddMembers()"><span data-zh="批量生成添加命令" data-en="Generate batch commands">批量生成添加命令</span></button><span class=muted>如起始 1 数量 3 → muse-1…muse-3 各一条，逐条复制或复制全部</span></div><div id=enroll-code-box style="display:none;flex-wrap:wrap;gap:12px;align-items:center;margin-top:14px;padding:14px;border:1px dashed var(--accent);border-radius:14px;max-width:100%;box-sizing:border-box"><span id=enroll-code style="font-family:ui-monospace,Menlo,Consolas,monospace;font-size:30px;font-weight:700;letter-spacing:3px;overflow-wrap:anywhere"></span><button class=btn onclick="copyEnrollCode()">复制</button><span class=muted id=enroll-countdown></span></div><div id=enroll-prompt-box style="display:none;margin-top:12px;max-width:100%"><label for=enroll-prompt><span data-zh="添加提示词（复制发给新 Muse，它粘贴执行即入驻）" data-en="Add prompt (send to the new Muse; it pastes and joins)">添加提示词（复制发给新 Muse，它粘贴执行即入驻）</span></label><textarea id=enroll-prompt readonly rows=8 style="width:100%;box-sizing:border-box"></textarea><button class=btn onclick="copyEnrollPrompt()"><span data-zh="复制提示词" data-en="Copy prompt">复制提示词</span></button></div><p class=status id=enroll-status></p><script>document.getElementById("enroll-hub").value=location.origin+(location.pathname==="/"?"":(location.pathname.endsWith("/")?location.pathname.slice(0,-1):location.pathname));</script><h3><span data-zh="配置下发（自更新）" data-en="Config push (self-update)">配置下发（自更新）</span></h3><p class=muted>改新地址后版本+1，worker 轮询时自动改本地 host 并自测回滚，不用人再发邮件。</p><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;max-width:100%"><div class=field style="flex:1 1 220px;min-width:0"><label for=cc-hub><span data-zh="下发中枢地址" data-en="Push hub URL">下发中枢地址</span></label><input id=cc-hub style="width:100%;box-sizing:border-box"></div><div class=field style="flex:0 1 110px;min-width:0"><label for=cc-poll><span data-zh="轮询秒" data-en="Poll seconds">轮询秒</span></label><input id=cc-poll type=number min=5 max=3600 value=60 style="width:100%;box-sizing:border-box"></div><button class="btn btn-primary" onclick="pushClientConfig()"><span data-zh="下发配置" data-en="Push config">下发配置</span></button><span class=status id=cc-status></span></div><p class=muted>添加新成员默认预授权领取：窗口单次、过期作废、可在「管理 Muse」撤销。老成员只换中枢地址时取消勾选（只换 host、原令牌保留）；配对码仅备用。</p></div></section><section class="card page" id=members><h2 class=card-title><span data-zh="管理 Muse 成员" data-en="Manage Muse members">管理 Muse 成员</span>（在线/能力/并发/任务，重新预授权轮换令牌，撤销入驻令牌）</h2><div class=card-body><div class=row><button class=btn onclick="loadMembers()"><span data-zh="刷新成员" data-en="Refresh members">刷新成员</span></button><a class=btn href="#add-member">➕ 添加新 Muse</a><a class=btn href="#concurrency"><span data-zh="改并发 / 改名" data-en="Concurrency / rename">改并发 / 改名</span></a><span class=status id=members-status></span></div><div id=enroll-list><p class=muted>读取中…</p></div><h3><span data-zh="资源占用锁" data-en="Resource locks">资源占用锁</span></h3><div id=locks-list><p class=muted>读取中…</p></div><h3>待批授权清单（老大集中批）</h3><div id=auth-list><p class=muted>读取中…</p></div><button class="btn btn-primary" onclick="approveAllAuth()">批量批准全部待批站点</button><p class=muted>授权必须找老大，不能卡在那里：成员碰新链接/授权卡立即群聊报老大站点+任务，停放继续领其他任务。撤销入驻令牌后该 Muse 立即 401（环境变量绑定的令牌不受影响，须改 Secret/env）。重新预授权=生成新领取命令，领取后旧令牌失效。</p></div></section><section class="card page" id=dag><h2 class=card-title><span data-zh="任务依赖图" data-en="Task dependency graph">任务依赖图</span>（上游完成下游才可领取，点节点看详情）</h2><div class=card-body><div class=row><button class=btn onclick="loadDag()">刷新依赖图</button></div><div id=dag-box><p class=muted>读取中…</p></div></div></section><section class="card page" id=activity><h2 class=card-title><span data-zh="实时活动" data-en="Live activity">实时活动</span>（每 5 秒增量追加，不整页刷新）</h2><div class=card-body><div id=activity-list style="max-height:60vh;overflow-y:auto;max-width:100%"><p class=muted id=activity-empty>等待活动…</p></div><h3><span data-zh="定时派活" data-en="Scheduled dispatch">定时派活</span></h3><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;max-width:100%"><div class=field style="flex:1 1 160px;min-width:0"><label for=sched-title>标题</label><input id=sched-title style="width:100%;box-sizing:border-box"></div><div class=field style="flex:0 1 120px;min-width:0"><label for=sched-interval>周期（分钟）</label><input id=sched-interval type=number min=1 max=10080 value=60 style="width:100%;box-sizing:border-box"></div><div class=field style="flex:0 1 140px;min-width:0"><label for=sched-target>定向成员（可空）</label><input id=sched-target placeholder="公共池" style="width:100%;box-sizing:border-box"></div></div><div class=field><label for=sched-prompt>任务内容</label><textarea id=sched-prompt rows=3 style="width:100%;box-sizing:border-box"></textarea></div><div class=row><button class="btn btn-primary" onclick="createSchedule()">创建定时派活</button><span class=status id=sched-status></span></div><div id=schedules-list><p class=muted>读取中…</p></div></div></section><section class="card page" id=events><h2 class=card-title><span data-zh="事件 Trace" data-en="Event trace">事件 Trace</span>（最近100条，点任务看事件链）</h2><div class=card-body><div class=table-wrap><table class="data events-table"><thead><tr><th class=ev-seq>#<th>事件<th>任务<th>执行者<th>详情</thead><tbody>{''.join(ev_rows)}</tbody></table></div><details><summary>汇总报告（Markdown）</summary><pre id="summary">{esc(summary_md)}</pre></details></div></section><section class="card page" id=settings><h2 class=card-title><span data-zh="设置" data-en="Settings">设置</span></h2><div class=card-body><p class=status id=settings-status>读取中…</p><h3><span data-zh="主人令牌 / 登录密码" data-en="Owner token / login password">主人令牌 / 登录密码</span></h3><p class=muted>改完旧令牌与旧登录会话立即失效（本浏览器自动续登录）；用旧令牌的脚本/API 须同步换新。新令牌至少 32 位随机字符，只存哈希。</p><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;max-width:100%"><div class=field style="flex:1 1 200px;min-width:0"><label for=set-cur-token>当前令牌</label><input id=set-cur-token type=password autocomplete=current-password style="width:100%;box-sizing:border-box"></div><div class=field style="flex:1 1 200px;min-width:0"><label for=set-new-token>新令牌</label><input id=set-new-token type=password autocomplete=new-password style="width:100%;box-sizing:border-box"></div><div class=field style="flex:1 1 200px;min-width:0"><label for=set-new-token2>再输一次新令牌</label><input id=set-new-token2 type=password autocomplete=new-password style="width:100%;box-sizing:border-box"></div><button class=btn onclick="genOwnerToken()">🎲 生成新令牌</button><button class="btn btn-primary" onclick="changeOwnerToken()">修改主人令牌</button></div><h3>界面</h3><div class=row><button class=btn onclick="toggleLang()">🌐 切换语言 / Switch language</button><button class=btn onclick="toggleTheme()">🌙 深色模式 / Dark mode</button></div><h3>其他设置</h3><div class=row><a class=btn href="#concurrency">并发设置</a><a class=btn href="#members">管理 Muse（额度/优先级/撤销令牌）</a><a class=btn href="#add-member">添加新 Muse / 配置下发</a></div></div></section></main>{_BOARD_JS}</body>"""
    return apply_base_path(html_out, base_path)
