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
                 "system": "系统"}
AVATAR_CHARS = {"owner": "主", "muse-main": "大", "muse-2": "二",
                "muse-3": "三", "muse-4": "四", "muse-5": "五",
                "system": "系"}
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


_BOARD_JS = """
<script>async function postJson(path,body){const r=await fetch(path,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify(body)});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||r.status);return d;}
async function sendMsg(){const to=document.getElementById("msg-to").value;const text=document.getElementById("msg-text").value.trim();if(!text)return;const body=to.startsWith("thread:")?{thread_id:to.slice(7),text}:{to,text};try{await postJson("/api/chat",body);document.getElementById("msg-status").textContent="已发送（不自动刷新）";}catch(e){document.getElementById("msg-status").textContent="发送失败："+e.message;}}
function toggleChip(el){if(el.dataset.to==="all"){document.querySelectorAll(".chip").forEach(c=>c.classList.remove("on"));el.classList.add("on");}else{document.querySelector('.chip[data-to="all"]')?.classList.remove("on");el.classList.toggle("on");if(!document.querySelector(".chip.on"))document.querySelector('.chip[data-to="all"]').classList.add("on");}}
async function sendChatBar(){const text=document.getElementById("chat-text").value.trim();if(!text)return;const sel=[...document.querySelectorAll(".chip.on")].map(c=>c.dataset.to);const body=sel.includes("all")||!sel.length?{to:"all",text}:{recipients:sel,text};try{const d=await postJson("/api/chat",body);document.getElementById("chat-text").value="";document.getElementById("chat-status").textContent="已发送，唤醒 "+(d.wake_tasks||[]).length+" 人（不自动刷新）";}catch(e){document.getElementById("chat-status").textContent="发送失败："+e.message;}}
function filterTasks(){const q=document.getElementById("task-search").value.toLowerCase();document.querySelectorAll("tr[data-search]").forEach(r=>r.style.display=r.dataset.search.includes(q)?"":"none");}
async function manageTask(id,action){const body=action==="reassign"?{assigned_worker:document.getElementById("batch-target").value}:{};try{await postJson("/api/tasks/"+id+"/"+action,body);document.getElementById("manage-status").textContent="已"+action+"（刷新看最新）";}catch(e){document.getElementById("manage-status").textContent="失败："+e.message;}}
async function batchManage(action){const ids=[...document.querySelectorAll(".task-check:checked")].map(c=>c.value);if(action!=="cleanup_terminal"&&!ids.length){document.getElementById("manage-status").textContent="先勾选任务";return;}try{const d=await postJson("/api/tasks/batch",{action,ids,assigned_worker:document.getElementById("batch-target").value});document.getElementById("manage-status").textContent="完成 "+d.done.length+"，跳过 "+d.skipped.length+"（刷新看最新）";}catch(e){document.getElementById("manage-status").textContent="失败："+e.message;}}
let pastedArtifacts=[];document.getElementById("task-prompt").addEventListener("paste",async e=>{const items=[...(e.clipboardData?.items||[])].filter(i=>i.type.startsWith("image/"));if(!items.length)return;e.preventDefault();const target=document.getElementById("task-target").value;for(const it of items){const f=it.getAsFile();if(!f)continue;const name=f.name&&f.name!=="image.png"?f.name:"paste-"+Date.now()+".png";document.getElementById("paste-list").textContent="粘贴上传中："+name;try{const up=await fetch("/api/files?name="+encodeURIComponent(name)+"&to="+encodeURIComponent(target||"all"),{method:"POST",headers:{"content-type":f.type||"image/png"},body:f});const uj=await up.json().catch(()=>({}));if(!up.ok)throw new Error(uj.error||up.status);pastedArtifacts.push({name,url:(uj.file&&uj.file.id)||uj.id});document.getElementById("paste-list").textContent="已粘贴上传 "+pastedArtifacts.length+" 张图（派活时带上）";}catch(err){document.getElementById("paste-list").textContent="粘贴上传失败："+err.message;}}});
async function dispatchTask(){const title=document.getElementById("task-title").value.trim();const prompt=document.getElementById("task-prompt").value.trim();const target=document.getElementById("task-target").value;const priority=Number(document.getElementById("task-priority").value);if(!title||!prompt){document.getElementById("task-status").textContent="标题和内容都要填";return;}const body={title,prompt,priority,context:"主人看板派活",acceptance:"回报结果"};if(target)body.assigned_worker=target;const files=document.getElementById("task-file").files;if(pastedArtifacts.length)body.artifacts=[...pastedArtifacts];if(files.length){body.artifacts=body.artifacts||[];for(const f of files){const up=await fetch("/api/files?name="+encodeURIComponent(f.name)+"&to="+encodeURIComponent(target||"all"),{method:"POST",headers:{"content-type":f.type||"application/octet-stream"},body:f});const uj=await up.json().catch(()=>({}));if(!up.ok)throw new Error("附件上传失败："+(uj.error||up.status));body.artifacts.push({name:f.name,url:(uj.file&&uj.file.id)||uj.id});}}try{const d=await postJson("/api/tasks",body);pastedArtifacts=[];document.getElementById("paste-list").textContent="粘贴图片即上传中枢附件";document.getElementById("task-status").textContent="已派活 "+(d.task?.id||"").slice(0,8);}catch(e){document.getElementById("task-status").textContent="派活失败："+e.message;}}
async function saveConcurrency(name){const inp=document.getElementById("conc-"+name);const st=document.getElementById("conc-status-"+name);let v=Number(inp.value);if(!Number.isInteger(v)||v<5||v>32){st.textContent="填5到32的整数";return;}try{const d=await postJson("/api/workers",{worker:name,max_concurrency:v});const r=await fetch("/api/workers");const j=await r.json();const back=(j.workers||[]).find(w=>w.name===name);const eff=back?back.max_concurrency:d.max_concurrency;inp.value=eff;st.textContent="已保存，读回 "+eff+" 个任务";}catch(e){st.textContent="保存失败："+e.message;}}
async function saveRename(name){const inp=document.getElementById("rename-"+name);const st=document.getElementById("rename-status-"+name);try{const d=await postJson("/api/workers/rename",{worker:name,display_name:inp.value});st.textContent="已改名："+d.display_name;}catch(e){st.textContent="改名失败："+e.message;}}
async function exportMarkdown(){let md=document.getElementById("summary").textContent;const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([md],{type:"text/markdown;charset=utf-8"}));a.download="muse-summary-report.md";a.click();}
let enrollExpiresAt=0,enrollTimer=null;
function escHtml(x){return String(x??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function enrollCountdown(){const el=document.getElementById("enroll-countdown");if(!el)return;const left=Math.max(0,Math.round(enrollExpiresAt-Date.now()/1000));el.textContent=left>0?("剩余 "+Math.floor(left/60)+" 分 "+(left%60)+" 秒，过期作废"):"已过期，请重新生成";if(left<=0&&enrollTimer){clearInterval(enrollTimer);enrollTimer=null;}}
async function loadEnrollStatus(){const box=document.getElementById("enroll-list");if(!box)return;try{const r=await fetch("/api/enroll/status");const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);const enr=d.enrolled||[];const pend=(d.codes||[]).filter(c=>c.state==="pending");const pre=(d.preauth||[]).filter(c=>c.state==="pending");box.innerHTML=(enr.length?enr.map(w=>'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:6px 0;max-width:100%"><span class="badge badge-blue">'+escHtml(w.worker)+'</span><span class=muted>已入驻 '+escHtml(new Date(w.enrolled_at*1000).toLocaleString())+' · 并发 '+escHtml(w.max_concurrency)+'</span></div>').join(""):'<p class=muted>暂无已入驻 worker</p>')+(pre.length?pre.map(c=>'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:6px 0;max-width:100%"><span class="badge badge-amber">'+escHtml(c.worker)+'</span><span class=muted>预授权待领取，'+escHtml(new Date(c.expires_at*1000).toLocaleString())+' 过期</span><button class="btn btn-sm" onclick="revokePreauth(\''+escHtml(c.worker)+'\')">撤销</button></div>').join(""):"")+(pend.length?pend.map(c=>'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:6px 0;max-width:100%"><span class="badge badge-amber">'+escHtml(c.worker)+'</span><span class=muted>配对码待兑换，'+escHtml(new Date(c.expires_at*1000).toLocaleString())+' 过期</span></div>').join(""):"");}catch(e){box.innerHTML='<p class=muted>入驻状态读取失败：'+escHtml(e.message)+'</p>';}}
async function revokePreauth(w){try{await postJson("/api/enroll/preauthorize/revoke",{worker:w});loadEnrollStatus();}catch(e){}}
async function pushClientConfig(){const st=document.getElementById("cc-status");try{const d=await postJson("/api/client-config",{hub_url:document.getElementById("cc-hub").value.trim(),poll_seconds:Number(document.getElementById("cc-poll").value)||60});st.textContent="已下发 v"+d.version+" "+d.hub_url;}catch(e){st.textContent="下发失败："+e.message;}}
async function createSwitchPackage(){const worker=document.getElementById("enroll-worker").value.trim();const st=document.getElementById("enroll-status");if(!worker){st.textContent="先填 worker 名";return;}const body={worker,mode:(document.getElementById("enroll-claim")||{}).checked?"claim":(document.getElementById("enroll-pairing")||{}).checked?"pairing":"host",hub_url:document.getElementById("enroll-hub").value.trim(),ttl_minutes:Number(document.getElementById("enroll-ttl").value)||30,max_concurrency:Number(document.getElementById("enroll-mc").value)||5};const caps=document.getElementById("enroll-caps").value.trim();if(caps)body.capabilities=caps.split(",").map(x=>x.trim()).filter(Boolean);try{const d=await postJson("/api/enroll/switch-package",body);document.getElementById("enroll-code").textContent=d.code||(d.mode==="claim"?"预授权领取，无配对码":"只换 host，无配对码");document.getElementById("enroll-code-box").style.display="flex";document.getElementById("enroll-prompt").value=d.prompt;document.getElementById("enroll-prompt-box").style.display="block";enrollExpiresAt=d.expires_at;enrollCountdown();if(enrollTimer)clearInterval(enrollTimer);enrollTimer=setInterval(enrollCountdown,1000);st.textContent="一键切换包已生成，复制提示词发给 "+d.worker+" 粘贴执行";loadEnrollStatus();}catch(e){st.textContent="生成失败："+e.message;}}
async function copyEnrollPrompt(){const st=document.getElementById("enroll-status");try{await navigator.clipboard.writeText(document.getElementById("enroll-prompt").value);st.textContent="一键切换提示词已复制";}catch(e){document.getElementById("enroll-prompt").select();st.textContent="复制失败，已选中提示词请手动复制";}}
async function copyEnrollCode(){const code=document.getElementById("enroll-code").textContent;const st=document.getElementById("enroll-status");try{await navigator.clipboard.writeText(code);st.textContent="配对码已复制";}catch(e){st.textContent="复制失败，请手动抄写："+code;}}
loadEnrollStatus();
function applyLang(l){document.querySelectorAll("[data-zh]").forEach(e=>{e.textContent=l==="en"?e.dataset.en:e.dataset.zh;});document.querySelectorAll("#lang-toggle,#lang-toggle-side").forEach(b=>b.textContent=l==="en"?"中文":"English");try{localStorage.setItem("hub-lang",l);}catch(e){}}
function toggleLang(){let cur="zh";try{cur=localStorage.getItem("hub-lang")||"zh";}catch(e){}applyLang(cur==="en"?"zh":"en");}
try{applyLang(localStorage.getItem("hub-lang")||"zh");}catch(e){}
function syncMenu(){const h=document.body.classList.contains("menu-open");const b=document.getElementById("menu-toggle");if(b)b.setAttribute("aria-expanded",h?"true":"false");}
function toggleMenu(){document.body.classList.toggle("menu-open");syncMenu();}
function closeMenu(){document.body.classList.remove("menu-open");syncMenu();}
syncMenu();
function syncTheme(){const d=document.documentElement.dataset.theme;const dark=d?d==="dark":matchMedia("(prefers-color-scheme: dark)").matches;const b=document.getElementById("theme-toggle");if(b)b.textContent=dark?"☀️":"🌙";}
function toggleTheme(){const d=document.documentElement.dataset.theme;const dark=d?d==="dark":matchMedia("(prefers-color-scheme: dark)").matches;const next=dark?"light":"dark";document.documentElement.dataset.theme=next;try{localStorage.setItem("hub-theme",next);}catch(e){}syncTheme();}syncTheme();
function showPage(){let id=(location.hash||"#tasks").slice(1);const map={dispatch:"page-dispatch"};let el=document.getElementById(map[id]||id);if(!el||!el.classList.contains("page")){id="tasks";el=document.getElementById("tasks");}document.querySelectorAll(".page").forEach(e=>e.classList.toggle("on",e===el));document.querySelectorAll(".sidebar a[data-page]").forEach(a=>a.classList.toggle("on",a.dataset.page===id));if(id==="chat"){const wx=document.querySelector(".wx");if(wx)requestAnimationFrame(()=>{wx.scrollTop=wx.scrollHeight;});}}
document.querySelectorAll("a.stat[data-filter]").forEach(a=>a.addEventListener("click",()=>{const st=a.dataset.filter;const was=a.classList.contains("on");document.querySelectorAll("a.stat[data-filter]").forEach(x=>x.classList.remove("on"));if(!was)a.classList.add("on");setTimeout(()=>{document.querySelectorAll("#tasks [data-status],#results [data-status]").forEach(e=>{e.style.display=(!was&&e.dataset.status!==st)?"none":"";});},50);}));
document.querySelectorAll(".sidebar a[data-page]").forEach(a=>a.addEventListener("click",()=>{if(innerWidth>900)return;closeMenu();}));
addEventListener("hashchange",showPage);showPage();</script>"""


def render_board(*, version, tasks, counts, workers, worker_names,
                 events, messages, threads, summary_md):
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
            f'<tr><td>#{e["seq"]}</td><td>{esc(e.get("type"))}</td>'
            f'<td>{task_cell}</td>'
            f'<td>{esc(name_of(e["worker"]) if e.get("worker") else "—")}'
            f'</td><td class=muted>'
            f'{esc(json.dumps(e.get("detail") or {}, ensure_ascii=False)[:160])}'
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
                out + f'<div class=wx-sys>{esc(m.get("text") or "")}</div>')
            continue
        me = m.get("from") == "owner"
        to = str(m.get("to") or "")
        dest = ("群聊「" + thread_title.get(m.get("thread_id"),
                str(m.get("thread_id") or "")[:8]) + "」"
                if to.startswith("thread:") else name_of(to))
        files = "".join(
            f'<div class=file><a href="/api/files/{esc(f["id"])}">'
            f'{esc(f.get("name"))}</a> ({f.get("size")}B, sha256:'
            f'{esc(str(f.get("sha256") or "")[:12])}…)</div>'
            for f in m.get("files") or [])
        mention = re.sub(
            r"@(老大|老二|老三|老四|老五|muse-main|muse-[2-5])",
            r"<b>@\1</b>", esc(m.get("text") or ""))
        chat_rows.append(
            out + f'<div class="wx-row{" me" if me else ""}">'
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
            f'<tr><td><span class="badge badge-blue">'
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
            f'<td>{active_n} 在跑</td>'
            f'<td><input type=number min=5 max=32 step=1 value={eff} '
            f'id="conc-{esc(name)}" style="width:5em"> 个任务</td>'
            f'<td><button class="btn btn-sm btn-primary" '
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

    recip_opts = ('<option value="all">全体（all）</option>' + "".join(
        f'<option value="{esc(w)}">{esc(name_of(w))}（{esc(w)}）</option>'
        for w in worker_names) + "".join(
        f'<option value="thread:{esc(t["id"])}">群聊「'
        f'{esc(t.get("title") or t["id"][:8])}」</option>'
        for t in threads))
    target_opts = ('<option value="">不限（谁先领谁做）</option>'
                   + "".join(
        f'<option value="{esc(w)}">{esc(name_of(w))}（{esc(w)}）</option>'
        for w in worker_names))
    chips = ('<button type=button class="chip on" data-to=all '
             'onclick="toggleChip(this)">全体</button>' + "".join(
        f'<button type=button class=chip data-to="{esc(w)}" '
        f'onclick="toggleChip(this)">{esc(name_of(w))}</button>'
        for w in worker_names))
    stat_chips = "".join(
        f'<a class=stat href="#{"results" if k in ("done", "failed", "canceled") else "tasks"}" '
        f'data-filter={k} title="点击看{STATUS_ZH.get(k, k)}详情">'
        f'<b>{v}</b><span>{status_label(k)}</span></a>'
        for k, v in counts.items())

    return f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Muse Task Coordinator</title><style>{BOARD_CSS}</style><script>try{{var t=localStorage.getItem("hub-theme");if(t)document.documentElement.dataset.theme=t;}}catch(e){{}}</script><body class=has-topbar><header class=topbar><button id=menu-toggle class=icon-btn onclick="toggleMenu()" aria-expanded=true title="菜单 / Menu">☰</button><div class=logo><span class=logo-mark>M</span><span class=logo-text data-zh="Muse 中枢" data-en="Muse Hub">Muse 中枢</span><span class=logo-version>v{esc(version)}</span></div><div class=topbar-spacer></div><button id=lang-toggle class=icon-btn onclick="toggleLang()" title="切换语言 / Switch language">English</button><button id=theme-toggle class=icon-btn onclick="toggleTheme()" title="深色模式 / Dark mode">🌙</button><a class=icon-btn href="https://github.com/jimu2000/muse-task-coordinator" target=_blank rel=noopener title="GitHub">{GITHUB_SVG}</a><a class=icon-btn href="#concurrency" title="设置 / Settings">⚙️</a><form method=post action=/logout><button class=icon-btn><span data-zh="退出" data-en="Log out">退出</span></button></form></header><div class=menu-mask onclick="closeMenu()"></div><aside class=sidebar><a href="#tasks" data-page=tasks><span class=nav-ico>📋</span><span class=nav-label data-zh="任务" data-en="Tasks">任务</span><span class=cnt>{len(active)}</span></a><a href="#results" data-page=results><span class=nav-ico>📦</span><span class=nav-label data-zh="结果/产物" data-en="Results">结果/产物</span><span class=cnt>{len(terminal)}</span></a><a href="#chat" data-page=chat><span class=nav-ico>💬</span><span class=nav-label data-zh="群聊" data-en="Group chat">群聊</span><span class=cnt>{len(messages)}</span></a><a href="#dispatch" data-page=dispatch><span class=nav-ico>🚀</span><span class=nav-label data-zh="派活" data-en="Dispatch">派活</span></a><a href="#events" data-page=events><span class=nav-ico>🧾</span><span class=nav-label data-zh="事件 Trace" data-en="Event trace">事件 Trace</span></a><a href="#concurrency" data-page=concurrency><span class=nav-ico>⚙️</span><span class=nav-label data-zh="并发设置" data-en="Concurrency">并发设置</span><span class=cnt>{len(worker_names)}</span></a><a href="#enroll" data-page=enroll><span class=nav-ico>🔑</span><span class=nav-label data-zh="一键切换" data-en="Switch">一键切换</span></a><a href="#tally" data-page=tally><span class=nav-ico>📊</span><span class=nav-label data-zh="压测" data-en="Stress tally">压测</span></a><div class=spacer></div><button id=lang-toggle-side class="btn side-lang" onclick="toggleLang()">English</button><button class="btn side-export" onclick="exportMarkdown()"><span data-zh="导出汇总报告" data-en="Export report">导出汇总报告</span></button>{DEPLOY_BTN}</aside><main class=wrap><div class=stats>{stat_chips}</div><section class="card page" id=tasks><h1 class=card-title><span data-zh="任务看板" data-en="Tasks">任务看板</span></h1><div class=card-body><div class="row toolbar"><input id=task-search placeholder="搜索任务/状态/成员" oninput="filterTasks()"><select id=batch-target><option value="">改派给…</option>{''.join(f'<option value="{esc(w)}">{esc(name_of(w))}</option>' for w in worker_names)}</select><button class="btn btn-sm" onclick="batchManage('cancel')">批量取消</button><button class="btn btn-sm" onclick="batchManage('approve')">批量放行</button><button class="btn btn-sm" onclick="batchManage('retry')">批量重试</button><button class="btn btn-sm" onclick="batchManage('reassign')">批量改派</button><button class="btn btn-sm" onclick="batchManage('delete')">批量删除</button><button class="btn btn-sm btn-wide" onclick="batchManage('cleanup_terminal')">清理已完成/已取消</button><span class=status id=manage-status></span></div><div class=table-wrap><table class="data tasks-table"><thead><tr><th><th>任务/管理<th>状态<th>执行者<th>结果/产物</thead><tbody>{''.join(rows)}</tbody></table></div></div></section><section class="card page" id=results><h2 class=card-title><span data-zh="结果/产物" data-en="Results / artifacts">结果/产物</span>（最近 {len(terminal)} 条已结束任务，点标题看详情、展开看全文）</h2><div class=card-body>{''.join(result_rows) or '<p class=muted>暂无已结束任务</p>'}</div></section><section class="card page" id=tally><h2 class=card-title><span data-zh="压测统计" data-en="Stress tally">压测统计</span>（图片/txt/zip，各 /20）</h2><div class=card-body><div class=table-wrap><table class=data><thead><tr><th>发送者<th>图片<th>txt<th>zip</thead><tbody>{tally_rows}</tbody></table></div></div></section><section class="card page" id=chat><h2 class=card-title><span data-zh="群聊" data-en="Group chat">群聊</span>（最近 {len(messages)} 条）</h2><div class=card-body><div class=wx>{''.join(chat_rows) or '<div class=wx-sys>暂无消息</div>'}</div><p class=muted>@老二 打开网页 https://example.com —— 自动派任务给老二打开并回传要点</p><div class=chat-bar><div class=chip-row>{chips}</div><div class=chat-input-row><input id=chat-text placeholder="发消息…（可选全体/多选/单选成员）" onkeydown="if(event.key==='Enter')sendChatBar()"><button class="btn btn-primary" onclick="sendChatBar()">发送</button></div><span class=status id=chat-status></span></div></div></section><div class=page id=page-dispatch><div class=grid><section class=card><h2 class=card-title>发消息</h2><div class=card-body><div class=field><label for=msg-to>发给</label><select id=msg-to>{recip_opts}</select></div><div class=field><label for=msg-text>内容</label><input id=msg-text placeholder="给小弟的话…"></div><div class=row><button class="btn btn-primary" onclick="sendMsg()">发送</button><span class=status id=msg-status></span></div></div></section><section class=card><h2 class=card-title>派活指挥（派活即授权）</h2><div class=card-body><div class=field><label for=task-title>任务标题</label><input id=task-title placeholder="任务标题"></div><div class=row><div class=field><label for=task-target>定向小弟</label><select id=task-target>{target_opts}</select></div><div class=field><label for=task-priority>优先级</label><select id=task-priority><option value=500>普通</option><option value=900>急</option><option value=100>低</option></select></div></div><div class=field><label for=task-file>图片/附件（进中枢，详情可见）</label><input type=file id=task-file accept="image/*" multiple></div><div class=field><label for=task-prompt>任务内容</label><textarea id=task-prompt rows=4 placeholder="任务内容（写全背景、验收标准；可直接粘贴图片）"></textarea><div class=muted id=paste-list>粘贴图片即上传中枢附件</div></div><div class=row><button class="btn btn-primary" onclick="dispatchTask()">派活</button><span class=status id=task-status></span></div></div></section></div></div><section class="card page" id=concurrency><h2 class=card-title><span data-zh="并发设置" data-en="Concurrency">并发设置</span>（每人同时任务数量，默认5，下限5，上限32）</h2><div class=card-body><div class=table-wrap><table class=data><thead><tr><th>小弟<th>当前<th>任务数量<th>操作</thead><tbody>{''.join(conc_rows)}</tbody></table></div><p class=muted>保存后立即生效：存量低于5自动按5，改大改小以保存值为准。</p></div></section><section class="card page" id=enroll><h2 class=card-title><span data-zh="一键切换包" data-en="One-click switch package">一键切换包</span>（默认只换 host、原令牌保留；勾选配对码备用才生成码）</h2><div class=card-body><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;max-width:100%"><div class=field style="flex:1 1 160px;min-width:0"><label for=enroll-worker>worker 名</label><input id=enroll-worker list=enroll-worker-list placeholder="如 muse-2" style="width:100%;box-sizing:border-box"><datalist id=enroll-worker-list>{''.join(f'<option value="{esc(w)}">' for w in worker_names)}</datalist></div><div class=field style="flex:0 1 110px;min-width:0"><label for=enroll-ttl>有效期（分钟）</label><input id=enroll-ttl type=number min=1 max=1440 value=30 style="width:100%;box-sizing:border-box"></div><div class=field style="flex:0 1 110px;min-width:0"><label for=enroll-mc>并发上限</label><input id=enroll-mc type=number min=5 max=32 value=5 style="width:100%;box-sizing:border-box"></div><div class=field style="flex:1 1 180px;min-width:0"><label for=enroll-caps>能力上限（可选，逗号分隔）</label><input id=enroll-caps placeholder="留空不限" style="width:100%;box-sizing:border-box"></div><div class=field style="flex:1 1 220px;min-width:0"><label for=enroll-hub>新中枢地址</label><input id=enroll-hub style="width:100%;box-sizing:border-box"></div><label class=muted><input type=checkbox id=enroll-claim> 预授权领取（无码，令牌丢失/401）</label><label class=muted><input type=checkbox id=enroll-pairing> 配对码备用</label><button class="btn btn-primary" onclick="createSwitchPackage()">生成一键切换包</button></div><div id=enroll-code-box style="display:none;flex-wrap:wrap;gap:12px;align-items:center;margin-top:14px;padding:14px;border:1px dashed var(--accent);border-radius:14px;max-width:100%;box-sizing:border-box"><span id=enroll-code style="font-family:ui-monospace,Menlo,Consolas,monospace;font-size:30px;font-weight:700;letter-spacing:3px;overflow-wrap:anywhere"></span><button class=btn onclick="copyEnrollCode()">复制</button><span class=muted id=enroll-countdown></span></div><div id=enroll-prompt-box style="display:none;margin-top:12px;max-width:100%"><label for=enroll-prompt>一键切换提示词（复制发给 worker）</label><textarea id=enroll-prompt readonly rows=8 style="width:100%;box-sizing:border-box"></textarea><button class=btn onclick="copyEnrollPrompt()">复制提示词</button></div><p class=status id=enroll-status></p><script>document.getElementById("enroll-hub").value=location.origin+(location.pathname==="/"?"":(location.pathname.endsWith("/")?location.pathname.slice(0,-1):location.pathname));</script><h3>配置下发（自更新）</h3><p class=muted>改新地址后版本+1，worker 轮询时自动改本地 host 并自测回滚，不用人再发邮件。</p><div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;max-width:100%"><div class=field style="flex:1 1 220px;min-width:0"><label for=cc-hub>下发中枢地址</label><input id=cc-hub style="width:100%;box-sizing:border-box"></div><div class=field style="flex:0 1 110px;min-width:0"><label for=cc-poll>轮询秒</label><input id=cc-poll type=number min=10 max=3600 value=60 style="width:100%;box-sizing:border-box"></div><button class="btn btn-primary" onclick="pushClientConfig()">下发配置</button><span class=status id=cc-status></span></div><h3>已入驻 / 待兑换</h3><div id=enroll-list><p class=muted>读取中…</p></div><p class=muted>默认只换 host：原令牌有效就不要兑换。令牌丢失/401 勾预授权领取（无码、单次、过期作废、可撤销）或配对码备用。</p></div></section><section class="card page" id=events><h2 class=card-title><span data-zh="事件 Trace" data-en="Event trace">事件 Trace</span>（最近100条，点任务看事件链）</h2><div class=card-body><div class=table-wrap><table class=data><thead><tr><th>#<th>事件<th>任务<th>执行者<th>详情</thead><tbody>{''.join(ev_rows)}</tbody></table></div><details><summary>汇总报告（Markdown）</summary><pre id="summary">{esc(summary_md)}</pre></details></div></section></main>{_BOARD_JS}</body>"""
