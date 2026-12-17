"""Zero-dependency local Web Dashboard for ultra-memory (`python3 -m ultra_memory ui`).

Provides an auditable, interactive browser UI to search memories, inspect the
temporal knowledge graph, add new memories, and delete outdated ones.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse
from typing import Any

from . import __version__
from .engine import MemoryEngine


_HTML_PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>ultra-memory v{__version__} Dashboard</title>
<style>
  :root {{ --bg:#0d1117; --card:#161b22; --border:#30363d; --text:#e6edf3; --muted:#8b949e; --accent:#58a6ff; --danger:#f85149; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); }}
  header {{ padding:16px 24px; border-bottom:1px solid var(--border); display:flex; align-items:center; justify-content:space-between; }}
  header h1 {{ margin:0; font-size:18px; }}
  .badge {{ background:#1f6feb33; color:var(--accent); padding:3px 8px; border-radius:12px; font-size:12px; }}
  main {{ max-width:1100px; margin:20px auto; padding:0 20px; display:grid; grid-template-columns:2fr 1fr; gap:20px; }}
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
      <button style="width:100%" onclick="addMem()">Remember</button>
    </div>
    <div class="card">
      <h3 style="margin-top:0">Temporal Knowledge Graph</h3>
      <div id="edges" class="meta">Loading...</div>
    </div>
  </aside>
</main>
<script>
async function loadStats() {{
  const s = await (await fetch('/api/stats')).json();
  document.getElementById('stats').textContent = `Active: ${{s.active}} · Superseded: ${{s.superseded}} · Scopes: ${{s.scopes.length}}`;
}}
async function search() {{
  const q = document.getElementById('q').value.trim();
  const url = q ? `/api/recall?q=${{encodeURIComponent(q)}}` : '/api/list';
  const items = await (await fetch(url)).json();
  document.getElementById('list').innerHTML = items.map(m => `
    <div class="mem">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <strong>[${{m.kind}}] ${{m.title}}</strong>
        <button class="del" onclick="delMem('${{m.id}}')">Forget</button>
      </div>
      <div style="margin-top:4px;font-size:14px">${{m.content}}</div>
      <div class="meta">${{m.id}} · ${{m.scope}} · tier=${{m.tier}} · imp=${{m.importance}}</div>
    </div>
  `).join('') || '<div class="meta">No memories found.</div>';
}}
async function loadEdges() {{
  const edges = await (await fetch('/api/graph')).json();
  document.getElementById('edges').innerHTML = edges.map(e => `
    <div class="edge"><strong>${{e.subject}}</strong> <em>${{e.predicate}}</em> <strong>${{e.object}}</strong></div>
  `).join('') || 'No active graph triples yet.';
}}
async function addMem() {{
  const body = {{
    kind: document.getElementById('kind').value,
    title: document.getElementById('title').value,
    content: document.getElementById('content').value
  }};
  if (!body.content.trim()) return;
  await fetch('/api/remember', {{ method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify(body) }});
  document.getElementById('title').value = '';
  document.getElementById('content').value = '';
  refresh();
}}
async function delMem(id) {{
  await fetch(`/api/forget?id=${{encodeURIComponent(id)}}`, {{ method:'DELETE' }});
  refresh();
}}
function refresh() {{ loadStats(); search(); loadEdges(); }}
refresh();
</script>
</body>
</html>
"""


def run_ui(host: str = "127.0.0.1", port: int = 3210, engine: MemoryEngine | None = None) -> None:
    eng = engine or MemoryEngine(default_agent="web-ui")

    class _UIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/":
                body = _HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/api/stats":
                self._send_json(eng.store.stats())
                return
            if parsed.path == "/api/list":
                items = eng.store.list_memories(limit=50)
                self._send_json([m.to_dict() for m in items])
                return
            if parsed.path == "/api/recall":
                q = qs.get("q", [""])[0]
                hits = eng.recall(q, top_k=20)
                self._send_json([m.to_dict() for m in hits])
                return
            if parsed.path == "/api/graph":
                self._send_json(eng.graph.list_edges(limit=50))
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/remember":
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                res = eng.remember(
                    content=data.get("content", ""),
                    title=data.get("title") or None,
                    kind=data.get("kind", "fact"),
                    source_agent="web-ui",
                )
                self._send_json(res)
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/forget":
                rid = parse_qs(parsed.query).get("id", [""])[0]
                self._send_json({"id": rid, "deleted": eng.store.delete(rid)})
                return
            self.send_response(404)
            self.end_headers()

    server = HTTPServer((host, port), _UIHandler)
    print(f"[ultra-memory] Web Dashboard running at http://{host}:{port}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
