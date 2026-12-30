"""Zero-dependency local Web Dashboard for ultra-memory (`python3 -m ultra_memory ui`).

Thread-safe (ThreadingHTTPServer), XSS-hardened (strict DOM textContent / escaping),
and interactive: search memories, filter by scope/kind, inspect code-drift alerts,
view the temporal knowledge graph, add/update/delete memories.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__
from .engine import MemoryEngine


_HTML_PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>ultra-memory v{__version__} Dashboard</title>
<style>
  :root {{ --bg:#0d1117; --card:#161b22; --border:#30363d; --text:#e6edf3; --muted:#8b949e; --accent:#58a6ff; --warn:#d29922; --danger:#f85149; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); }}
  header {{ padding:16px 24px; border-bottom:1px solid var(--border); display:flex; align-items:center; justify-content:space-between; }}
  header h1 {{ margin:0; font-size:18px; }}
  .badge {{ background:#1f6feb33; color:var(--accent); padding:3px 8px; border-radius:12px; font-size:12px; }}
  .stale {{ background:#d2992233; color:#e3b341; padding:2px 6px; border-radius:6px; font-size:11px; margin-left:6px; }}
  main {{ max-width:1120px; margin:20px auto; padding:0 20px; display:grid; grid-template-columns:2fr 1fr; gap:20px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; }}
  input, select, textarea, button {{ font:inherit; border-radius:6px; border:1px solid var(--border); background:#0d1117; color:var(--text); padding:8px 10px; }}
  button {{ cursor:pointer; background:#238636; border-color:#2ea043; font-weight:600; }}
  button.del {{ background:transparent; border-color:var(--danger); color:var(--danger); padding:3px 8px; font-size:12px; }}
  .row {{ display:flex; gap:8px; margin-bottom:12px; }}
  .mem {{ border-bottom:1px solid var(--border); padding:10px 0; }}
  .mem:last-child {{ border-bottom:none; }}
  .meta {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .edge {{ font-size:13px; padding:6px 0; border-bottom:1px solid var(--border); }}
</style>
</head>
<body>
<header>
  <h1>ultra-memory <span class="badge">v{__version__} · SQLite FTS5 + Temporal Graph</span></h1>
  <div id="stats" class="meta">Loading...</div>
</header>
<main>
  <section class="card">
    <div class="row">
      <input id="q" style="flex:1" placeholder="Search memories (Chinese / English / long sentence)..." />
      <select id="filterKind">
        <option value="">All kinds</option>
        <option value="decision">decision</option>
        <option value="lesson">lesson</option>
        <option value="preference">preference</option>
        <option value="fact">fact</option>
        <option value="episode">episode</option>
      </select>
      <button onclick="search()">Recall</button>
    </div>
    <div id="list"></div>
  </section>
  <aside style="display:flex;flex-direction:column;gap:16px;">
    <div class="card">
      <h3 style="margin-top:0">Add Memory</h3>
      <div class="row"><select id="kind" style="flex:1"><option>decision</option><option>lesson</option><option>preference</option><option>fact</option></select></div>
      <div class="row"><input id="title" style="flex:1" placeholder="Short title" /></div>
      <div class="row"><textarea id="content" rows="3" style="flex:1" placeholder="Content..."></textarea></div>
      <div class="row"><input id="tags" style="flex:1" placeholder="Tags (comma-separated, optional)" /></div>
      <button style="width:100%" onclick="addMem()">Remember</button>
    </div>
    <div class="card">
      <h3 style="margin-top:0">Temporal Knowledge Graph</h3>
      <div id="edges" class="meta">Loading...</div>
    </div>
  </aside>
</main>
<script>
function esc(str) {{
  return String(str ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}
async function loadStats() {{
  const s = await (await fetch('/api/stats')).json();
  document.getElementById('stats').textContent = `Active: ${{s.active}} · Superseded: ${{s.superseded}} · Scopes: ${{s.scopes.length}}`;
}}
async function search() {{
  const q = document.getElementById('q').value.trim();
  const kind = document.getElementById('filterKind').value;
  const params = new URLSearchParams();
  if (q) params.set('q', q);
  if (kind) params.set('kind', kind);
  const url = (q ? '/api/recall' : '/api/list') + (params.toString() ? `?${{params}}` : '');
  const items = await (await fetch(url)).json();
  const listEl = document.getElementById('list');
  listEl.replaceChildren();
  if (!items.length) {{
    const empty = document.createElement('div');
    empty.className = 'meta';
    empty.textContent = 'No memories found.';
    listEl.appendChild(empty);
    return;
  }}
  for (const m of items) {{
    const wrap = document.createElement('div');
    wrap.className = 'mem';
    const top = document.createElement('div');
    top.style.cssText = 'display:flex;justify-content:space-between;align-items:center;gap:8px';

    const titleWrap = document.createElement('div');
    const strong = document.createElement('strong');
    strong.textContent = `[${{m.kind}}] ${{m.title}}`;
    titleWrap.appendChild(strong);

    if (m.metadata && Array.isArray(m.metadata.code_drift) && m.metadata.code_drift.length) {{
      const stale = document.createElement('span');
      stale.className = 'stale';
      stale.textContent = 'STALE: ' + m.metadata.code_drift.map(d => `${{d.file}}(${{d.status}})`).join(', ');
      titleWrap.appendChild(stale);
    }}

    const delBtn = document.createElement('button');
    delBtn.className = 'del';
    delBtn.textContent = 'Forget';
    delBtn.addEventListener('click', () => delMem(m.id));

    top.appendChild(titleWrap);
    top.appendChild(delBtn);

    const body = document.createElement('div');
    body.style.cssText = 'margin-top:4px;font-size:14px;white-space:pre-wrap';
    body.textContent = m.content;

    const meta = document.createElement('div');
    meta.className = 'meta';
    const tagText = (m.tags && m.tags.length) ? ` · tags=${{m.tags.join(',')}}` : '';
    meta.textContent = `${{m.id}} · ${{m.scope}} · tier=${{m.tier}} · imp=${{m.importance}}${{tagText}}`;

    wrap.appendChild(top);
    wrap.appendChild(body);
    wrap.appendChild(meta);
    listEl.appendChild(wrap);
  }}
}}
async function loadEdges() {{
  const edges = await (await fetch('/api/graph')).json();
  const container = document.getElementById('edges');
  container.replaceChildren();
  if (!edges.length) {{
    container.textContent = 'No active graph triples yet.';
    return;
  }}
  for (const e of edges) {{
    const row = document.createElement('div');
    row.className = 'edge';
    row.innerHTML = `<strong>${{esc(e.subject)}}</strong> <em>${{esc(e.predicate)}}</em> <strong>${{esc(e.object)}}</strong>`;
    container.appendChild(row);
  }}
}}
async function addMem() {{
  const tagsRaw = document.getElementById('tags').value;
  const body = {{
    kind: document.getElementById('kind').value,
    title: document.getElementById('title').value,
    content: document.getElementById('content').value,
    tags: tagsRaw ? tagsRaw.split(',').map(t => t.trim()).filter(Boolean) : []
  }};
  if (!body.content.trim()) return;
  await fetch('/api/remember', {{ method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify(body) }});
  document.getElementById('title').value = '';
  document.getElementById('content').value = '';
  document.getElementById('tags').value = '';
  refresh();
}}
async function delMem(id) {{
  await fetch(`/api/forget?id=${{encodeURIComponent(id)}}`, {{ method:'DELETE' }});
  refresh();
}}
document.getElementById('q').addEventListener('keydown', e => {{ if (e.key === 'Enter') search(); }});
document.getElementById('filterKind').addEventListener('change', search);
function refresh() {{ loadStats(); search(); loadEdges(); }}
refresh();
</script>
</body>
</html>
"""


def create_ui_server(
    host: str = "127.0.0.1", port: int = 3210, engine: MemoryEngine | None = None
) -> ThreadingHTTPServer:
    """Create a configured Web Dashboard ThreadingHTTPServer instance."""
    eng = engine or MemoryEngine(default_agent="web-ui")

    class _UIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 2_000_000:
                    return None
                raw = self.rfile.read(length).decode("utf-8")
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/":
                body = _HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/api/stats":
                self._send_json(eng.store.stats())
                return
            if parsed.path == "/api/list":
                kind = qs.get("kind", [None])[0] or None
                items = eng.store.list_memories(kind=kind, limit=50)
                self._send_json([m.to_dict() for m in items])
                return
            if parsed.path == "/api/recall":
                q = qs.get("q", [""])[0]
                kind = qs.get("kind", [None])[0] or None
                hits = eng.recall(q, kind=kind, top_k=20)
                self._send_json([m.to_dict() for m in hits])
                return
            if parsed.path == "/api/graph":
                self._send_json(eng.graph.list_edges(limit=50))
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/remember":
                data = self._read_json_body()
                if not data or not str(data.get("content", "")).strip():
                    self._send_json({"error": "Invalid JSON body or empty content"}, status=400)
                    return
                res = eng.remember(
                    content=str(data.get("content", "")),
                    title=data.get("title") or None,
                    kind=str(data.get("kind", "fact")),
                    tags=data.get("tags") if isinstance(data.get("tags"), list) else None,
                    source_agent="web-ui",
                )
                self._send_json(res)
                return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self) -> None:  # noqa: N802
            if self.path == "/api/update":
                data = self._read_json_body()
                if not data or not data.get("id"):
                    self._send_json({"error": "Missing memory id"}, status=400)
                    return
                res = eng.update_memory(
                    str(data["id"]),
                    title=data.get("title"),
                    content=data.get("content"),
                    kind=data.get("kind"),
                    tags=data.get("tags") if isinstance(data.get("tags"), list) else None,
                )
                status = 200 if res.get("status") == "updated" else 404
                self._send_json(res, status=status)
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/forget":
                rid = parse_qs(parsed.query).get("id", [""])[0]
                if not rid:
                    self._send_json({"error": "Missing id"}, status=400)
                    return
                self._send_json({"id": rid, "deleted": eng.store.delete(rid)})
                return
            self.send_response(404)
            self.end_headers()

    return ThreadingHTTPServer((host, port), _UIHandler)


def run_ui(host: str = "127.0.0.1", port: int = 3210, engine: MemoryEngine | None = None) -> None:
    server = create_ui_server(host=host, port=port, engine=engine)
    print(f"[ultra-memory] Web Dashboard running at http://{host}:{port}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
