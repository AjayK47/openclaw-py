"""
Control UI: Full web dashboard for OpenClaw gateway
====================================================

Serves a comprehensive web dashboard from FastAPI with:
  - Dashboard (health, channels, billing, presence)
  - WebChat (browser-based chat via WS)
  - Sessions (list, prune)
  - Config editor (view/edit gateway config as JSON)
  - Logs viewer (real-time streaming)
  - Cron manager (view/toggle/trigger scheduled tasks)

Reference:
    reference-repo/ui/ (Lit-based SPA)
    reference-repo/src/gateway/control-ui.ts
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"

# ── Shared CSS + Layout ──────────────────────────────────────

_SHARED_STYLES = """
<style>
  :root {
    --bg: #0f0f23; --bg2: #1a1a2e; --bg3: #1e1e3f; --bg4: #252547;
    --fg: #e0e0e0; --fg2: #aaa; --fg3: #666;
    --accent: #3b82f6; --accent2: #8b5cf6; --green: #4ade80; --red: #ef4444;
    --orange: #f59e0b; --border: rgba(255,255,255,0.08); --radius: 12px;
  }
  * { margin:0; padding:0; box-sizing:border-box; }
  body { font-family: -apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
         background: var(--bg); color: var(--fg); min-height: 100vh; }
  a { color: var(--accent); text-decoration: none; }
  code, pre { font-family: 'SF Mono',Menlo,monospace; }
  .header { background: linear-gradient(135deg, #1a1a3e, #2d1b69);
            padding: 12px 20px; display: flex; align-items: center; gap: 12px;
            border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 100; }
  .header h1 { font-size: 18px; font-weight: 600; }
  .header .dot { width: 8px; height: 8px; border-radius: 50%; background: #666; display: inline-block; }
  .header .dot.ok { background: var(--green); }
  .nav { display: flex; gap: 4px; margin-left: auto; flex-wrap: wrap; }
  .nav a { color: var(--fg2); font-size: 13px; padding: 5px 12px;
           border-radius: 8px; transition: all .2s; }
  .nav a:hover, .nav a.active { background: rgba(255,255,255,.12); color: #fff; }
  .content { padding: 24px; max-width: 1100px; margin: 0 auto; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px,1fr)); gap: 14px; }
  .card { background: var(--bg3); border: 1px solid var(--border);
          border-radius: var(--radius); padding: 18px; }
  .card h3 { font-size: 11px; color: var(--fg3); text-transform: uppercase; letter-spacing: 1.2px; }
  .card .val { font-size: 26px; font-weight: 700; margin-top: 6px;
               background: linear-gradient(135deg, var(--accent), var(--accent2));
               -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
  .card .sub { font-size: 11px; color: var(--fg3); margin-top: 2px; }
  .section { margin-top: 28px; }
  .section h2 { font-size: 15px; margin-bottom: 10px; }
  table { width: 100%; border-collapse: collapse; }
  th, td { padding: 8px 12px; text-align: left; border-bottom: 1px solid var(--border); }
  th { font-size: 11px; color: var(--fg3); text-transform: uppercase; letter-spacing: .8px; }
  td { font-size: 13px; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 11px; font-weight: 600; }
  .badge.ok { background: rgba(74,222,128,.15); color: var(--green); }
  .badge.warn { background: rgba(245,158,11,.15); color: var(--orange); }
  .badge.err { background: rgba(239,68,68,.15); color: var(--red); }
  .btn { background: var(--accent); color: #fff; border: none; border-radius: 8px;
         padding: 7px 16px; font-size: 13px; cursor: pointer; transition: .2s; }
  .btn:hover { filter: brightness(1.1); }
  .btn.sm { padding: 4px 10px; font-size: 12px; }
  .btn.danger { background: var(--red); }
  .btn.outline { background: transparent; border: 1px solid var(--border); color: var(--fg2); }
  .btn.outline:hover { border-color: var(--accent); color: var(--accent); }
  .empty { text-align: center; padding: 40px; color: var(--fg3); }
  .flex { display: flex; align-items: center; gap: 8px; }
  .flex-between { display: flex; justify-content: space-between; align-items: center; }
  .mt { margin-top: 16px; }
  .editor { width: 100%; min-height: 400px; background: var(--bg); border: 1px solid var(--border);
            border-radius: 8px; padding: 14px; color: var(--fg); font-family: 'SF Mono',Menlo,monospace;
            font-size: 13px; resize: vertical; outline: none; }
  .editor:focus { border-color: var(--accent); }
  .log-container { background: #000; border-radius: 8px; padding: 14px; max-height: 500px;
                   overflow-y: auto; font-family: 'SF Mono',Menlo,monospace; font-size: 12px;
                   line-height: 1.6; }
  .log-line { white-space: pre-wrap; word-break: break-all; }
  .log-line.info { color: #60a5fa; }
  .log-line.warn { color: var(--orange); }
  .log-line.error { color: var(--red); }
  .log-line.debug { color: #555; }
  .toast { position: fixed; bottom: 20px; right: 20px; background: var(--bg3);
           border: 1px solid var(--border); border-radius: 10px; padding: 12px 20px;
           font-size: 13px; z-index: 1000; animation: slideIn .3s ease; }
  @keyframes slideIn { from { transform: translateY(20px); opacity: 0; } }
</style>
"""

def _nav(active: str) -> str:
    pages = [
        ("chat", "Chat"), ("dashboard", "Dashboard"), ("sessions", "Sessions"),
        ("config", "Config"), ("logs", "Logs"), ("cron", "Cron"),
    ]
    links = "".join(
        f'<a href="/{p}" class="{"active" if p == active else ""}">{label}</a>'
        for p, label in pages
    )
    return f"""
<div class="header">
  <h1>OpenClaw</h1>
  <span class="dot ok" id="statusDot"></span>
  <div class="nav">{links}</div>
</div>"""


def _page(title: str, active: str, body: str, scripts: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>OpenClaw — {title}</title>
{_SHARED_STYLES}
</head>
<body>
{_nav(active)}
<div class="content">
{body}
</div>
{scripts}
</body>
</html>"""


# ── Mount all routes ──────────────────────────────────────

def mount_control_ui(app: FastAPI, *, base_path: str = "") -> None:
    """Mount the full Control UI routes on a FastAPI app."""

    @app.get(f"{base_path}/chat", response_class=HTMLResponse)
    async def webchat_page() -> str:
        return _render_webchat()

    @app.get(f"{base_path}/dashboard", response_class=HTMLResponse)
    async def dashboard_page() -> str:
        return _render_dashboard()

    @app.get(f"{base_path}/sessions", response_class=HTMLResponse)
    async def sessions_page() -> str:
        return _render_sessions()

    @app.get(f"{base_path}/config", response_class=HTMLResponse)
    async def config_page() -> str:
        return _render_config()

    @app.get(f"{base_path}/logs", response_class=HTMLResponse)
    async def logs_page() -> str:
        return _render_logs()

    @app.get(f"{base_path}/cron", response_class=HTMLResponse)
    async def cron_page() -> str:
        return _render_cron()

    # ── API endpoints for UI ──────────────────────────────
    @app.get(f"{base_path}/api/config")
    async def api_get_config() -> JSONResponse:
        """Return current config as JSON."""
        try:
            from openclaw.config import get_config
            cfg = get_config()
            return JSONResponse(cfg.model_dump(mode="json") if hasattr(cfg, "model_dump") else {})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

    @app.post(f"{base_path}/api/config")
    async def api_save_config(request: Request) -> JSONResponse:
        """Save config (JSON body)."""
        try:
            body = await request.json()
            from openclaw.config import save_config
            save_config(body)
            return JSONResponse({"ok": True})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get(f"{base_path}/api/billing")
    async def api_billing() -> JSONResponse:
        try:
            from openclaw.infra.billing import get_billing_tracker
            return JSONResponse(get_billing_tracker().summary())
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

    @app.get(f"{base_path}/api/presence")
    async def api_presence() -> JSONResponse:
        try:
            from openclaw.infra.presence import get_presence_store
            store = get_presence_store()
            entries = store.list_active()
            return JSONResponse([{
                "host": e.host, "ip": e.ip, "mode": e.mode,
                "platform": e.platform_name, "version": e.version,
            } for e in entries])
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

    @app.post(f"{base_path}/api/sessions/prune")
    async def api_prune_sessions(request: Request) -> JSONResponse:
        """Prune stale sessions."""
        try:
            body = await request.json()
            max_age_hours = body.get("max_age_hours", 24)
            from openclaw.sessions.pruning import prune_stale_sessions
            pruned = await prune_stale_sessions(max_age_hours=max_age_hours)
            return JSONResponse({"pruned": pruned})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

    @app.get(f"{base_path}/api/cron")
    async def api_get_cron() -> JSONResponse:
        try:
            from openclaw.cron import get_cron_manager
            mgr = get_cron_manager()
            return JSONResponse(mgr.list_jobs_serializable())
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

    @app.post(f"{base_path}/api/cron/trigger")
    async def api_trigger_cron(request: Request) -> JSONResponse:
        try:
            body = await request.json()
            job_id = body.get("job_id", "")
            from openclaw.cron import get_cron_manager
            mgr = get_cron_manager()
            await mgr.trigger(job_id)
            return JSONResponse({"ok": True})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

    log.info("control_ui_mounted", extra={"base_path": base_path or "/"})


# ──────────────────────────────────────────────────────────
# PAGE RENDERERS
# ──────────────────────────────────────────────────────────

def _render_webchat() -> str:
    return _page("WebChat", "chat", """
<div id="messages" style="flex:1; overflow-y:auto; padding:16px 0; display:flex; flex-direction:column; gap:12px; min-height: 60vh;"></div>
<div id="typing" style="padding:4px 0; font-size:12px; color:var(--fg3); min-height:20px;"></div>
<div style="display:flex; gap:10px; margin-top:8px; align-items:flex-end;">
  <textarea id="input" placeholder="Type a message..." rows="1"
    style="flex:1; background:var(--bg); border:1px solid var(--border); border-radius:10px;
           padding:10px 14px; color:var(--fg); font-family:inherit; font-size:14px; resize:none; outline:none;"
    onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();sendMessage()}"></textarea>
  <button class="btn" onclick="sendMessage()" id="sendBtn">Send</button>
  <button class="btn outline" onclick="newChat()" title="Start a new chat session"
    style="padding:8px 12px; font-size:13px; white-space:nowrap;">New Chat</button>
</div>
""", """<script>
const messagesEl = document.getElementById('messages');
const inputEl = document.getElementById('input');
const typingEl = document.getElementById('typing');
let ws = null, reqId = 0, pendingText = '', activeRunId = null;

// ── Session persistence ──────────────────────────────────────
const STORAGE_KEY_SESSION = 'openclaw_chat_sessionKey';
const STORAGE_KEY_MESSAGES = 'openclaw_chat_messages';

function getSessionKey() {
  let sk = localStorage.getItem(STORAGE_KEY_SESSION);
  if (!sk) { sk = 'agent:main:webchat:direct:browser-' + Date.now(); localStorage.setItem(STORAGE_KEY_SESSION, sk); }
  return sk;
}
const sessionKey = getSessionKey();

function saveMessages() {
  try { localStorage.setItem(STORAGE_KEY_MESSAGES, JSON.stringify(chatHistory)); } catch(e) {}
}
function loadMessages() {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY_MESSAGES)||'[]'); } catch(e) { return []; }
}
let chatHistory = loadMessages();

// ── Markdown renderer ────────────────────────────────────────
function mdToHtml(md) {
  // Extract images FIRST (before HTML escaping corrupts data URLs)
  var images = [];
  var h = md.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, function(match, alt, url) {
    var placeholder = '___IMG_' + images.length + '___';
    images.push('<img src="' + url + '" alt="' + alt + '" style="max-width:280px;margin:10px 0;border-radius:8px;background:#fff;display:block;">');
    return placeholder;
  });
  // Now escape HTML
  h = h.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  // Headings
  h = h.replace(/^### (.+)$/gm,'<strong style="font-size:15px;">$1</strong>')
    .replace(/^## (.+)$/gm,'<strong style="font-size:16px;">$1</strong>')
    .replace(/^# (.+)$/gm,'<strong style="font-size:18px;">$1</strong>');
  h = h.replace(/[*][*](.+?)[*][*]/g,'<strong>$1</strong>');
  h = h.replace(/[*](.+?)[*]/g,'<em>$1</em>');
  h = h.replace(/`([^`]+)`/g,'<code style="background:rgba(255,255,255,0.08);padding:1px 5px;border-radius:4px;font-size:13px;">$1</code>');
  h = h.replace(/^- (.+)$/gm,'&bull; $1');
  h = h.split(String.fromCharCode(10)).join('<br>');
  // Restore images
  for (var i = 0; i < images.length; i++) {
    h = h.replace('___IMG_' + i + '___', images[i]);
  }
  return h;
}

// ── WebSocket connection ─────────────────────────────────────
function connect() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  ws = new WebSocket(proto + '//' + location.host + '/ws');
  ws.onopen = () => {
    document.getElementById('statusDot').className = 'dot ok';
    ws.send(JSON.stringify({ type:'req', id:'r-'+(++reqId), method:'connect',
      params:{ minProtocol:3, maxProtocol:3, client:{ id:'webchat-ui', version:'0.1.0', platform:'browser', mode:'ui' } } }));
  };
  ws.onmessage = (e) => {
    const f = JSON.parse(e.data);
    if (f.type==='event') {
      const p = f.payload||{};
      if (f.event==='chat') {
        const txt = (p.message&&p.message.content&&p.message.content[0]&&p.message.content[0].text)||'';
        if (p.state==='delta'&&txt) {
          activeRunId = p.runId||activeRunId;
          pendingText+=txt; typingEl.textContent='Typing...';
        }
        else if (p.state==='final') {
          activeRunId = null;
          const full=txt||pendingText;
          if(full) addMsg('assistant',full);
          pendingText=''; typingEl.textContent='';
        }
        else if (p.state==='error') {
          activeRunId = null;
          addMsg('system','Error: '+(p.errorMessage||'?'));
          typingEl.textContent=''; pendingText='';
        }
      }
      if (f.event==='agent') {
        const p2 = f.payload||{};
        const phase = (p2.data && p2.data.phase) || p2.phase;
        if (phase==='end'||phase==='error') { typingEl.textContent=''; activeRunId=null; }
      }
    }
  };
  ws.onclose = () => { document.getElementById('statusDot').className='dot'; setTimeout(connect,3000); };
}

// ── Send / display / persist ─────────────────────────────────
function sendMessage() {
  const t=inputEl.value.trim(); if(!t||!ws) return;
  addMsg('user',t); inputEl.value='';
  pendingText=''; activeRunId=null;
  ws.send(JSON.stringify({ type:'req', id:'r-'+(++reqId), method:'chat.send', params:{sessionKey,message:t} }));
}
function addMsg(role, text, skipSave) {
  const d=document.createElement('div');
  d.style.cssText='max-width:80%;padding:10px 14px;border-radius:12px;font-size:14px;line-height:1.5;word-break:break-word;'
    + (role==='user' ? 'align-self:flex-end;background:var(--accent);color:white;' :
       role==='assistant' ? 'align-self:flex-start;background:var(--bg3);border:1px solid var(--border);' :
       'align-self:center;color:var(--fg3);font-size:12px;');
  if (role==='assistant') { d.innerHTML=mdToHtml(text); }
  else { d.textContent=text; }
  messagesEl.appendChild(d); messagesEl.scrollTop=messagesEl.scrollHeight;
  if (!skipSave && role!=='system') {
    chatHistory.push({role,text});
    saveMessages();
  }
}

function newChat() {
  chatHistory = [];
  localStorage.removeItem(STORAGE_KEY_SESSION);
  localStorage.removeItem(STORAGE_KEY_MESSAGES);
  location.reload();
}

// ── Init: restore history or show welcome ────────────────────
function restoreHistory() {
  if (chatHistory.length > 0) {
    chatHistory.forEach(m => addMsg(m.role, m.text, true));
  } else {
    addMsg('system','Welcome to OpenClaw WebChat.', true);
  }
}
restoreHistory();
connect();
</script>""")


def _render_dashboard() -> str:
    return _page("Dashboard", "dashboard", """
<div id="loading" class="empty">Loading dashboard...</div>
<div id="main" style="display:none">
  <div class="cards" id="cards">
    <div class="card"><h3>Status</h3><div class="val" id="c-status">-</div><div class="sub" id="c-version"></div></div>
    <div class="card"><h3>Clients</h3><div class="val" id="c-clients">-</div><div class="sub">connected</div></div>
    <div class="card"><h3>Sessions</h3><div class="val" id="c-sessions">-</div><div class="sub">active</div></div>
    <div class="card"><h3>Channels</h3><div class="val" id="c-channels">-</div><div class="sub">registered</div></div>
  </div>
  <div class="section">
    <h2>Billing</h2>
    <div class="cards" id="billing-cards">
      <div class="card"><h3>Total Calls</h3><div class="val" id="b-calls">0</div></div>
      <div class="card"><h3>Total Tokens</h3><div class="val" id="b-tokens">0</div></div>
      <div class="card"><h3>Total Cost</h3><div class="val" id="b-cost">$0.00</div></div>
    </div>
  </div>
  <div class="section">
    <h2>Presence</h2>
    <table><thead><tr><th>Host</th><th>IP</th><th>Platform</th><th>Mode</th></tr></thead>
    <tbody id="presence-tbody"></tbody></table>
  </div>
  <div class="section">
    <h2>Channel Status</h2>
    <table><thead><tr><th>Channel</th><th>State</th><th>Configured</th></tr></thead>
    <tbody id="ch-tbody"></tbody></table>
  </div>
</div>
""", """<script>
async function load() {
  try {
    const [health, billing, presence] = await Promise.all([
      fetch('/api/health').then(r=>r.json()).catch(()=>({})),
      fetch('/api/billing').then(r=>r.json()).catch(()=>({})),
      fetch('/api/presence').then(r=>r.json()).catch(()=>[]),
    ]);
    document.getElementById('loading').style.display='none';
    document.getElementById('main').style.display='block';
    document.getElementById('c-status').textContent=health.status||'ok';
    document.getElementById('c-version').textContent='v'+(health.version||'?');
    document.getElementById('c-clients').textContent=health.connectedClients||0;
    // Billing
    document.getElementById('b-calls').textContent=billing.total_calls||0;
    document.getElementById('b-tokens').textContent=(billing.total_tokens||0).toLocaleString();
    document.getElementById('b-cost').textContent='$'+(billing.total_cost_usd||0).toFixed(4);
    // Presence
    const ptb=document.getElementById('presence-tbody');
    (Array.isArray(presence)?presence:[]).forEach(p=>{
      const tr=document.createElement('tr');
      tr.innerHTML='<td>'+p.host+'</td><td>'+p.ip+'</td><td>'+p.platform+'</td><td><span class="badge ok">'+p.mode+'</span></td>';
      ptb.appendChild(tr);
    });
    if(!presence.length) ptb.innerHTML='<tr><td colspan="4" class="empty">No presence data</td></tr>';
  } catch(e) { document.getElementById('loading').textContent='Error: '+e.message; }
}
load(); setInterval(load, 30000);
</script>""")


def _render_sessions() -> str:
    return _page("Sessions", "sessions", """
<div class="flex-between">
  <h2>Sessions</h2>
  <div class="flex">
    <input id="prune-hours" type="number" value="24" min="1" max="720"
      style="width:60px; background:var(--bg); border:1px solid var(--border); border-radius:6px;
             padding:5px 8px; color:var(--fg); font-size:13px;">
    <button class="btn sm danger" onclick="pruneSessions()">Prune stale</button>
  </div>
</div>
<div id="loading" class="empty">Loading sessions...</div>
<table id="table" style="display:none">
  <thead><tr><th>Session Key</th><th>Title</th><th>Channel</th><th>Updated</th></tr></thead>
  <tbody id="tbody"></tbody>
</table>
<div id="prune-result" style="display:none; margin-top:12px; padding:10px; background:var(--bg3); border-radius:8px; font-size:13px;"></div>
""", """<script>
async function loadSessions() {
  const proto = location.protocol==='https:'?'wss:':'ws:';
  const ws = new WebSocket(proto+'//'+location.host+'/ws');
  ws.onopen = () => {
    ws.send(JSON.stringify({type:'req',id:'s1',method:'connect',params:{minProtocol:3,maxProtocol:3,client:{id:'sessions-ui',version:'0.1.0',platform:'browser',mode:'ui'}}}));
  };
  ws.onmessage = (e) => {
    const f=JSON.parse(e.data);
    if(f.type==='res'&&f.id==='s1'&&f.ok) ws.send(JSON.stringify({type:'req',id:'s2',method:'sessions.list',params:{}}));
    if(f.type==='res'&&f.id==='s2') {
      document.getElementById('loading').style.display='none';
      const ss=(f.payload&&f.payload.sessions)||[];
      if(!ss.length) { document.getElementById('loading').style.display='block'; document.getElementById('loading').textContent='No sessions.'; return; }
      document.getElementById('table').style.display='table';
      const tb=document.getElementById('tbody'); tb.innerHTML='';
      ss.forEach(s=>{
        const tr=document.createElement('tr');
        tr.innerHTML='<td><code>'+s.sessionKey+'</code></td><td>'+(s.title||'—')+'</td><td>'+(s.channel||'—')+'</td><td>'+(s.updatedAt?new Date(s.updatedAt).toLocaleString():'—')+'</td>';
        tb.appendChild(tr);
      });
      ws.close();
    }
  };
}
async function pruneSessions() {
  const h=document.getElementById('prune-hours').value||24;
  try {
    const r=await fetch('/api/sessions/prune',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({max_age_hours:parseInt(h)})});
    const d=await r.json();
    const el=document.getElementById('prune-result');
    el.style.display='block'; el.textContent='Pruned '+d.pruned+' stale session(s).';
    setTimeout(()=>el.style.display='none',5000);
    loadSessions();
  } catch(e) { alert('Prune error: '+e.message); }
}
loadSessions();
</script>""")


def _render_config() -> str:
    return _page("Config", "config", """
<div class="flex-between">
  <h2>Configuration Editor</h2>
  <div class="flex">
    <button class="btn outline sm" onclick="loadConfig()">Reload</button>
    <button class="btn sm" onclick="saveConfig()">Save</button>
  </div>
</div>
<div class="mt">
  <textarea id="config-editor" class="editor" spellcheck="false" placeholder="Loading config..."></textarea>
</div>
<div id="config-status" style="margin-top:8px; font-size:13px; color:var(--fg3);"></div>
""", """<script>
const editor=document.getElementById('config-editor');
const status=document.getElementById('config-status');
async function loadConfig() {
  try {
    const r=await fetch('/api/config');
    const d=await r.json();
    editor.value=JSON.stringify(d,null,2);
    status.textContent='Loaded at '+new Date().toLocaleTimeString();
    status.style.color='var(--fg3)';
  } catch(e) { status.textContent='Error: '+e.message; status.style.color='var(--red)'; }
}
async function saveConfig() {
  try {
    const body=JSON.parse(editor.value);
    const r=await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const d=await r.json();
    if(d.ok) { status.textContent='Saved at '+new Date().toLocaleTimeString(); status.style.color='var(--green)'; }
    else { status.textContent='Error: '+(d.error||'unknown'); status.style.color='var(--red)'; }
  } catch(e) { status.textContent='Parse error: '+e.message; status.style.color='var(--red)'; }
}
loadConfig();
</script>""")


def _render_logs() -> str:
    return _page("Logs", "logs", """
<div class="flex-between">
  <h2>Live Logs</h2>
  <div class="flex">
    <select id="log-level" onchange="filterLogs()"
      style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:5px 8px;color:var(--fg);font-size:13px;">
      <option value="all">All</option>
      <option value="info">Info+</option>
      <option value="warn">Warn+</option>
      <option value="error">Error</option>
    </select>
    <button class="btn outline sm" onclick="clearLogs()">Clear</button>
    <label style="font-size:13px;"><input type="checkbox" id="auto-scroll" checked> Auto-scroll</label>
  </div>
</div>
<div class="log-container mt" id="log-container"></div>
""", """<script>
const logEl=document.getElementById('log-container');
let allLogs=[];
const MAX_LOGS=2000;
function addLog(level, text) {
  allLogs.push({level,text}); if(allLogs.length>MAX_LOGS) allLogs.shift();
  filterLogs();
}
function filterLogs() {
  const f=document.getElementById('log-level').value;
  const levels={all:0,debug:0,info:1,warn:2,error:3};
  const minLevel=levels[f]||0;
  logEl.innerHTML='';
  allLogs.forEach(l=>{
    if((levels[l.level]||0)>=minLevel) {
      const d=document.createElement('div');
      d.className='log-line '+l.level; d.textContent=l.text; logEl.appendChild(d);
    }
  });
  if(document.getElementById('auto-scroll').checked) logEl.scrollTop=logEl.scrollHeight;
}
function clearLogs() { allLogs=[]; logEl.innerHTML=''; }
// Connect to WS for live logs
function connectLogs() {
  const proto=location.protocol==='https:'?'wss:':'ws:';
  const ws=new WebSocket(proto+'//'+location.host+'/ws');
  ws.onopen=()=>{
    ws.send(JSON.stringify({type:'req',id:'log-1',method:'connect',params:{minProtocol:3,maxProtocol:3,client:{id:'logs-ui',version:'0.1.0',platform:'browser',mode:'ui'}}}));
    ws.send(JSON.stringify({type:'req',id:'log-2',method:'logs.subscribe',params:{}}));
  };
  ws.onmessage=(e)=>{
    const f=JSON.parse(e.data);
    if(f.type==='event'&&f.event==='log') {
      const p=f.payload||{};
      addLog(p.level||'info', (p.timestamp||'')+' ['+( p.level||'info').toUpperCase()+'] '+(p.subsystem||'')+' '+(p.message||''));
    }
  };
  ws.onclose=()=>setTimeout(connectLogs,3000);
}
connectLogs();
addLog('info', new Date().toISOString()+' [INFO] logs Logs viewer connected');
</script>""")


def _render_cron() -> str:
    return _page("Cron", "cron", """
<div class="flex-between">
  <h2>Scheduled Tasks</h2>
  <button class="btn outline sm" onclick="loadCron()">Refresh</button>
</div>
<div id="loading" class="empty">Loading cron jobs...</div>
<table id="cron-table" style="display:none">
  <thead><tr><th>ID</th><th>Schedule</th><th>Status</th><th>Last Run</th><th>Next Run</th><th>Actions</th></tr></thead>
  <tbody id="cron-tbody"></tbody>
</table>
""", """<script>
async function loadCron() {
  try {
    const r=await fetch('/api/cron');
    const jobs=await r.json();
    document.getElementById('loading').style.display='none';
    const arr=Array.isArray(jobs)?jobs:jobs.jobs||[];
    if(!arr.length) { document.getElementById('loading').style.display='block'; document.getElementById('loading').textContent='No scheduled tasks.'; return; }
    document.getElementById('cron-table').style.display='table';
    const tb=document.getElementById('cron-tbody'); tb.innerHTML='';
    arr.forEach(j=>{
      const tr=document.createElement('tr');
      const badge=j.enabled?'<span class="badge ok">active</span>':'<span class="badge warn">paused</span>';
      tr.innerHTML='<td><code>'+j.id+'</code></td><td>'+j.schedule+'</td><td>'+badge+'</td><td>'+(j.last_run||'—')+'</td><td>'+(j.next_run||'—')+'</td><td><button class="btn sm" onclick="triggerJob(\\''+j.id+'\\')">Run</button></td>';
      tb.appendChild(tr);
    });
  } catch(e) { document.getElementById('loading').textContent='Error: '+e.message; }
}
async function triggerJob(id) {
  try {
    await fetch('/api/cron/trigger',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job_id:id})});
    loadCron();
  } catch(e) { alert('Trigger error: '+e.message); }
}
loadCron();
</script>""")
