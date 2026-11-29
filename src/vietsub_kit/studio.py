from __future__ import annotations

import json
import mimetypes
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pymupdf as fitz
from PIL import Image

from vietsub_kit.cleaner import clean_pdf_pages
from vietsub_kit.exporter import export_final_pdf
from vietsub_kit.models import JobState, PageInfo, TextBlockRecord
from vietsub_kit.naming import build_output_filename
from vietsub_kit.typesetter import render_localized_pages


def apply_quick_replace(ws_dir: Path, old_text: str, new_text: str) -> dict[str, Any]:
    """Replace old_text -> new_text across translations_map.json & layout_overrides.json (0 Token)."""
    ws_dir = Path(ws_dir)
    if not old_text or old_text == new_text:
        return {"replaced_count": 0, "affected_pages": []}

    str_to_pages: dict[str, set[int]] = {}
    block_to_page: dict[str, int] = {}
    boxes_path = ws_dir / "layout_boxes.json"
    if boxes_path.exists():
        raw_boxes = json.loads(boxes_path.read_text(encoding="utf-8"))
        for item in raw_boxes.get("blocks", []):
            blk = TextBlockRecord.from_dict(item)
            str_to_pages.setdefault(blk.str_id, set()).add(blk.page_number)
            block_to_page[blk.block_id] = blk.page_number

    replaced_count = 0
    affected_pages: set[int] = set()

    trans_path = ws_dir / "translations_map.json"
    if trans_path.exists():
        translations: dict[str, str] = json.loads(trans_path.read_text(encoding="utf-8"))
        trans_changed = False
        for str_id, text_val in list(translations.items()):
            if isinstance(text_val, str) and old_text in text_val:
                occ = text_val.count(old_text)
                translations[str_id] = text_val.replace(old_text, new_text)
                replaced_count += occ
                affected_pages.update(str_to_pages.get(str_id, set()))
                trans_changed = True
        if trans_changed:
            trans_path.write_text(json.dumps(translations, ensure_ascii=False, indent=2), encoding="utf-8")

    overrides_path = ws_dir / "layout_overrides.json"
    if overrides_path.exists():
        overrides: dict[str, dict[str, Any]] = json.loads(overrides_path.read_text(encoding="utf-8"))
        ov_changed = False
        for block_id, ov in overrides.items():
            if isinstance(ov, dict) and isinstance(ov.get("custom_text"), str):
                custom_val = ov["custom_text"]
                if old_text in custom_val:
                    occ = custom_val.count(old_text)
                    ov["custom_text"] = custom_val.replace(old_text, new_text)
                    replaced_count += occ
                    if block_id in block_to_page:
                        affected_pages.add(block_to_page[block_id])
                    ov_changed = True
        if ov_changed:
            overrides_path.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "replaced_count": replaced_count,
        "affected_pages": sorted(affected_pages),
    }


def _render_studio_previews(ws_dir: Path) -> dict[int, dict[str, Any]]:
    """Render lightweight 108 DPI WebP previews of pages for offline Studio display."""
    preview_dir = ws_dir / "studio_previews"
    preview_dir.mkdir(parents=True, exist_ok=True)

    pdf_candidates = [
        ws_dir / "localized_draft.pdf",
        ws_dir / "cleaned_base.pdf",
    ]
    state_path = ws_dir / "progress.json"
    if state_path.exists():
        st = JobState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))
        if st.input_pdf:
            pdf_candidates.append(Path(st.input_pdf))

    chosen_pdf = next((p for p in pdf_candidates if p.exists()), None)
    if chosen_pdf is None:
        return {}

    index_path = ws_dir / "cleaned_pages_index.json"
    doc = fitz.open(chosen_pdf)
    previews: dict[int, dict[str, Any]] = {}
    try:
        if doc.is_encrypted or doc.needs_pass:
            doc.authenticate("")
        if index_path.exists() and chosen_pdf.name in {"localized_draft.pdf", "cleaned_base.pdf"}:
            idx_data = json.loads(index_path.read_text(encoding="utf-8"))
            pnos = [int(p) for p in idx_data.get("page_numbers", [])]
            if len(pnos) != len(doc):
                pnos = list(range(1, len(doc) + 1))
        else:
            pnos = list(range(1, len(doc) + 1))

        for doc_idx, pno in enumerate(pnos):
            page = doc[doc_idx]
            pix = page.get_pixmap(dpi=108, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            rel_name = f"studio_previews/page_{pno:03d}.webp"
            img.save(ws_dir / rel_name, format="WEBP", quality=82)
            previews[pno] = {
                "rel_path": rel_name,
                "width_pt": round(float(page.rect.width), 2),
                "height_pt": round(float(page.rect.height), 2),
            }
    finally:
        doc.close()
    return previews


def generate_static_review_html(ws_dir: Path) -> Path:
    """Generate a self-contained Vietnamese Review_Studio.html inside ws_dir."""
    ws_dir = Path(ws_dir)
    ws_dir.mkdir(parents=True, exist_ok=True)

    previews = _render_studio_previews(ws_dir)

    pages_list: list[dict[str, Any]] = []
    pa_path = ws_dir / "01_Page_Analysis.json"
    if pa_path.exists():
        raw_pa = json.loads(pa_path.read_text(encoding="utf-8"))
        for item in raw_pa.get("pages", []):
            pi = PageInfo.from_dict(item)
            prev = previews.get(pi.page_number, {})
            pages_list.append(
                {
                    "page_number": pi.page_number,
                    "width_pt": prev.get("width_pt", pi.width_pt),
                    "height_pt": prev.get("height_pt", pi.height_pt),
                    "preview_src": prev.get("rel_path", ""),
                }
            )
    else:
        for pno, prev in sorted(previews.items()):
            pages_list.append(
                {
                    "page_number": pno,
                    "width_pt": prev["width_pt"],
                    "height_pt": prev["height_pt"],
                    "preview_src": prev["rel_path"],
                }
            )

    blocks_list: list[dict[str, Any]] = []
    boxes_path = ws_dir / "layout_boxes.json"
    if boxes_path.exists():
        raw_boxes = json.loads(boxes_path.read_text(encoding="utf-8"))
        blocks_list = [TextBlockRecord.from_dict(b).to_dict() for b in raw_boxes.get("blocks", [])]

    trans_path = ws_dir / "translations_map.json"
    translations_map: dict[str, str] = (
        json.loads(trans_path.read_text(encoding="utf-8")) if trans_path.exists() else {}
    )

    ov_path = ws_dir / "layout_overrides.json"
    overrides_map: dict[str, dict[str, Any]] = (
        json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.exists() else {}
    )

    flagged_pages: list[int] = []
    game_title = "Board Game Rulebook"
    state_path = ws_dir / "progress.json"
    if state_path.exists():
        st = JobState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))
        flagged_pages = st.flagged_visual_pages
        if st.game_name:
            game_title = f"{st.game_name} ({st.doc_type})"

    payload = {
        "game_title": game_title,
        "pages": pages_list,
        "blocks": blocks_list,
        "translations_map": translations_map,
        "layout_overrides": overrides_map,
        "flagged_pages": flagged_pages,
        "generated_ts": int(time.time()),
    }
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    html = f"""<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>VietSub Review Studio — {game_title}</title>
  <style>
    :root {{
      --bg: #0f172a;
      --panel: #1e293b;
      --panel-alt: #273549;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-strong: #0284c7;
      --danger: #ef4444;
      --success: #22c55e;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      height: 100vh;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }}
    header {{
      padding: 10px 18px;
      background: var(--panel);
      border-bottom: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 10px;
      font-weight: 700;
      font-size: 15px;
    }}
    .badge {{
      font-size: 11px;
      padding: 2px 8px;
      border-radius: 999px;
      background: rgba(56, 189, 248, 0.16);
      color: var(--accent);
      border: 1px solid rgba(56, 189, 248, 0.35);
    }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    input, select, textarea, button {{
      font: inherit;
      color: var(--text);
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 6px 10px;
    }}
    button {{
      cursor: pointer;
      background: var(--panel-alt);
      font-weight: 600;
      transition: background 0.15s ease, border-color 0.15s ease;
    }}
    button:hover {{ border-color: var(--accent); }}
    button.primary {{
      background: var(--accent-strong);
      border-color: var(--accent);
      color: #fff;
    }}
    main {{
      flex: 1;
      display: grid;
      grid-template-columns: minmax(340px, 1.15fr) minmax(360px, 0.85fr);
      overflow: hidden;
    }}
    .preview-pane {{
      overflow: auto;
      padding: 18px;
      display: flex;
      justify-content: center;
      align-items: flex-start;
      background: #0b1120;
    }}
    .page-stage {{
      position: relative;
      box-shadow: 0 12px 32px rgba(0,0,0,0.5);
      background: #fff;
      max-width: 100%;
    }}
    .page-stage img {{
      display: block;
      width: 100%;
      height: auto;
      user-select: none;
    }}
    .bbox-overlay {{
      position: absolute;
      border: 1.5px solid rgba(56, 189, 248, 0.55);
      background: rgba(56, 189, 248, 0.06);
      cursor: pointer;
      transition: background 0.12s ease, border-color 0.12s ease;
    }}
    .bbox-overlay:hover, .bbox-overlay.active {{
      border-color: #f59e0b;
      background: rgba(245, 158, 11, 0.2);
      z-index: 5;
    }}
    .editor-pane {{
      border-left: 1px solid var(--border);
      background: var(--panel);
      overflow-y: auto;
      padding: 14px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    .block-card {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .block-card.active {{
      border-color: #f59e0b;
      box-shadow: 0 0 0 1px #f59e0b;
    }}
    .card-head {{
      display: flex;
      justify-content: space-between;
      font-size: 12px;
      color: var(--muted);
    }}
    .src-preview {{
      font-size: 12px;
      color: var(--muted);
      background: rgba(255,255,255,0.03);
      padding: 6px 8px;
      border-radius: 4px;
      border-left: 2px solid var(--border);
    }}
    .block-card textarea {{
      width: 100%;
      min-height: 62px;
      resize: vertical;
      line-height: 1.45;
    }}
    .controls-grid {{
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 8px;
      font-size: 12px;
    }}
    .controls-grid label {{
      display: flex;
      flex-direction: column;
      gap: 3px;
      color: var(--muted);
    }}
    .controls-grid input {{ width: 100%; padding: 4px 6px; }}
    #toast {{
      position: fixed;
      bottom: 16px;
      right: 16px;
      padding: 10px 16px;
      border-radius: 8px;
      background: #065f46;
      color: #fff;
      font-size: 13px;
      display: none;
      z-index: 50;
      box-shadow: 0 8px 24px rgba(0,0,0,0.4);
    }}
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span>VietSub Review Studio</span>
      <span class="badge">0-Token Post-Edit</span>
      <span style="color:var(--muted);font-weight:500" id="docTitle"></span>
    </div>
    <div class="toolbar">
      <label style="font-size:13px;color:var(--muted)">Trang:</label>
      <select id="pageSelect"></select>
      <input id="findInput" placeholder="Tìm thuật ngữ..." style="width:140px" />
      <input id="replaceInput" placeholder="Đổi thành..." style="width:140px" />
      <button id="quickReplaceBtn" title="Thay thế toàn bộ trong bộ nhớ (0 Token)">Thay nhanh</button>
      <button id="downloadJsonBtn">Tải layout_overrides.json</button>
      <button id="saveExportBtn" class="primary">Lưu & Xuất lại PDF</button>
    </div>
  </header>
  <main>
    <section class="preview-pane">
      <div class="page-stage" id="pageStage">
        <img id="pageImg" alt="Xem trước trang PDF" />
        <div id="overlayLayer"></div>
      </div>
    </section>
    <aside class="editor-pane" id="editorPane"></aside>
  </main>
  <div id="toast"></div>

  <script id="studioData" type="application/json">{safe_json}</script>
  <script>
    const DATA = JSON.parse(document.getElementById('studioData').textContent);
    const overrides = Object.assign({{}}, DATA.layout_overrides || {{}});
    const translations = Object.assign({{}}, DATA.translations_map || {{}});
    let currentPage = DATA.pages.length ? DATA.pages[0].page_number : 1;
    let activeBlockId = null;
    let previewBust = DATA.generated_ts || Date.now();

    document.getElementById('docTitle').textContent = DATA.game_title || '';
    const pageSelect = document.getElementById('pageSelect');

    function showToast(msg, isError) {{
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.style.background = isError ? '#991b1b' : '#065f46';
      t.style.display = 'block';
      clearTimeout(window.__toastTimer);
      window.__toastTimer = setTimeout(() => {{ t.style.display = 'none'; }}, 4000);
    }}

    function getEffectiveText(blk) {{
      const ov = overrides[blk.block_id] || {{}};
      if (ov.custom_text !== undefined && ov.custom_text !== '') return ov.custom_text;
      if (translations[blk.str_id]) return translations[blk.str_id];
      if (blk.auto_locked && blk.locked_translation) return blk.locked_translation;
      return blk.source_text || '';
    }}

    function ensureOverride(blockId) {{
      if (!overrides[blockId]) {{
        overrides[blockId] = {{ dx_pt: 0, dy_pt: 0, width_delta_pt: 0, font_scale: 1.0 }};
      }}
      return overrides[blockId];
    }}

    function renderPageOptions() {{
      pageSelect.innerHTML = '';
      const flaggedSet = new Set(DATA.flagged_pages || []);
      for (const p of DATA.pages) {{
        const opt = document.createElement('option');
        opt.value = p.page_number;
        opt.textContent = `Trang ${{p.page_number}}${{flaggedSet.has(p.page_number) ? ' ⚠️ Cần kiểm tra' : ''}}`;
        if (p.page_number === currentPage) opt.selected = true;
        pageSelect.appendChild(opt);
      }}
    }}

    function renderOverlays(pageObj, pageBlocks) {{
      const layer = document.getElementById('overlayLayer');
      layer.innerHTML = '';
      if (!pageObj || !pageObj.width_pt || !pageObj.height_pt) return;
      for (const blk of pageBlocks) {{
        const ov = overrides[blk.block_id] || {{}};
        const x = blk.bbox_pt.x + Number(ov.dx_pt || 0);
        const y = blk.bbox_pt.y + Number(ov.dy_pt || 0);
        const w = Math.max(6, blk.bbox_pt.width + Number(ov.width_delta_pt || 0));
        const h = Math.max(6, blk.bbox_pt.height);

        const div = document.createElement('div');
        div.className = 'bbox-overlay' + (blk.block_id === activeBlockId ? ' active' : '');
        div.style.left = (x / pageObj.width_pt * 100) + '%';
        div.style.top = (y / pageObj.height_pt * 100) + '%';
        div.style.width = (w / pageObj.width_pt * 100) + '%';
        div.style.height = (h / pageObj.height_pt * 100) + '%';
        div.title = `${{blk.block_id}} (${{blk.str_id}})`;
        div.onclick = () => {{
          activeBlockId = blk.block_id;
          renderCurrentPage();
          const card = document.getElementById('card-' + blk.block_id);
          if (card) card.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
        }};
        layer.appendChild(div);
      }}
    }}

    function renderCurrentPage() {{
      const pageObj = DATA.pages.find(p => p.page_number === currentPage);
      const img = document.getElementById('pageImg');
      if (pageObj && pageObj.preview_src) {{
        const sep = window.location.protocol.startsWith('http') ? `?t=${{previewBust}}` : '';
        img.src = pageObj.preview_src + sep;
      }} else {{
        img.removeAttribute('src');
      }}

      const pageBlocks = DATA.blocks.filter(b => b.page_number === currentPage);
      renderOverlays(pageObj, pageBlocks);

      const pane = document.getElementById('editorPane');
      pane.innerHTML = '';
      for (const blk of pageBlocks) {{
        const ov = overrides[blk.block_id] || {{ dx_pt: 0, dy_pt: 0, width_delta_pt: 0, font_scale: 1.0 }};
        const card = document.createElement('div');
        card.id = 'card-' + blk.block_id;
        card.className = 'block-card' + (blk.block_id === activeBlockId ? ' active' : '');

        const head = document.createElement('div');
        head.className = 'card-head';
        head.innerHTML = `<span><strong>${{blk.block_id}}</strong> · ${{blk.str_id}}</span><span>${{blk.category}} · ${{blk.font_size_pt}}pt</span>`;

        const srcDiv = document.createElement('div');
        srcDiv.className = 'src-preview';
        srcDiv.textContent = blk.source_text;

        const ta = document.createElement('textarea');
        ta.value = getEffectiveText(blk);
        ta.onfocus = () => {{ activeBlockId = blk.block_id; renderOverlays(pageObj, pageBlocks); }};
        ta.oninput = () => {{
          const entry = ensureOverride(blk.block_id);
          entry.custom_text = ta.value;
        }};

        const grid = document.createElement('div');
        grid.className = 'controls-grid';
        const fields = [
          ['dx_pt', 'Dịch X (pt)', 0.5, ov.dx_pt || 0],
          ['dy_pt', 'Dịch Y (pt)', 0.5, ov.dy_pt || 0],
          ['width_delta_pt', 'Rộng +/- (pt)', 1.0, ov.width_delta_pt || 0],
          ['font_scale', 'Cỡ chữ (x)', 0.02, ov.font_scale || 1.0],
        ];
        for (const [key, labelTxt, stepVal, initVal] of fields) {{
          const lbl = document.createElement('label');
          lbl.textContent = labelTxt;
          const inp = document.createElement('input');
          inp.type = 'number';
          inp.step = String(stepVal);
          inp.value = String(initVal);
          inp.oninput = () => {{
            const entry = ensureOverride(blk.block_id);
            entry[key] = Number(inp.value || 0);
            renderOverlays(pageObj, pageBlocks);
          }};
          lbl.appendChild(inp);
          grid.appendChild(lbl);
        }}

        card.appendChild(head);
        card.appendChild(srcDiv);
        card.appendChild(ta);
        card.appendChild(grid);
        pane.appendChild(card);
      }}
    }}

    pageSelect.onchange = () => {{
      currentPage = Number(pageSelect.value);
      renderCurrentPage();
    }};

    document.getElementById('quickReplaceBtn').onclick = () => {{
      const findTxt = document.getElementById('findInput').value;
      const repTxt = document.getElementById('replaceInput').value;
      if (!findTxt) return;
      let count = 0;
      for (const blk of DATA.blocks) {{
        const cur = getEffectiveText(blk);
        if (cur.includes(findTxt)) {{
          const occ = cur.split(findTxt).length - 1;
          count += occ;
          const entry = ensureOverride(blk.block_id);
          entry.custom_text = cur.split(findTxt).join(repTxt);
        }}
      }}
      renderCurrentPage();
      showToast(`Đã thay thế ${{count}} vị trí (0 Token). Bấm "Lưu & Xuất lại PDF" để cập nhật file!`);
    }};

    document.getElementById('downloadJsonBtn').onclick = () => {{
      const blob = new Blob([JSON.stringify(overrides, null, 2)], {{ type: 'application/json;charset=utf-8' }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'layout_overrides.json';
      a.click();
      URL.revokeObjectURL(url);
      showToast('Đã tải xuống layout_overrides.json!');
    }};

    document.getElementById('saveExportBtn').onclick = async () => {{
      if (!window.location.protocol.startsWith('http')) {{
        showToast('Đang mở chế độ file tĩnh: hãy bấm "Tải layout_overrides.json" hoặc chạy lệnh vietsub studio!', true);
        return;
      }}
      const btn = document.getElementById('saveExportBtn');
      btn.disabled = true;
      btn.textContent = 'Đang kết xuất PDF...';
      try {{
        const res = await fetch('/api/save-and-export', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ layout_overrides: overrides }}),
        }});
        const out = await res.json();
        if (!res.ok || !out.ok) throw new Error(out.error || 'Lỗi khi kết xuất PDF');
        previewBust = Date.now();
        DATA.flagged_pages = out.flagged_pages || [];
        renderPageOptions();
        renderCurrentPage();
        showToast(`Đã xuất PDF (${{out.elapsed_ms}} ms): ${{out.output_path}}`);
      }} catch (err) {{
        showToast('Lỗi: ' + err.message, true);
      }} finally {{
        btn.disabled = false;
        btn.textContent = 'Lưu & Xuất lại PDF';
      }}
    }};

    renderPageOptions();
    renderCurrentPage();
  </script>
</body>
</html>
"""
    out_html = ws_dir / "Review_Studio.html"
    out_html.write_text(html, encoding="utf-8")
    return out_html


def _resolve_export_target_for_studio(ws_dir: Path) -> Path:
    state_path = ws_dir / "progress.json"
    if state_path.exists():
        st = JobState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))
        if st.exported_pdf_path:
            return Path(st.exported_pdf_path)
        fname = st.proposed_filename or build_output_filename(
            st.game_name or "BoardGame",
            st.doc_type or "Rulebook",
        )
        out_dir = Path(st.output_dir) if st.output_dir else ws_dir
        return out_dir / fname
    return ws_dir / "BoardGame_VietSub_Rulebook.pdf"


def create_studio_server(ws_dir: Path, fonts_dir: Path, port: int = 8765) -> ThreadingHTTPServer:
    """Create a local ThreadingHTTPServer for Review_Studio.html and POST /api/save-and-export."""
    ws_root = Path(ws_dir).resolve()
    fonts_root = Path(fonts_dir).resolve()
    generate_static_review_html(ws_root)

    class StudioRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            rel = unquote(parsed.path).lstrip("/")
            if rel in {"", "index.html", "Review_Studio.html"}:
                target = ws_root / "Review_Studio.html"
            else:
                target = (ws_root / rel).resolve()
                if not str(target).startswith(str(ws_root)):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Forbidden path"})
                    return

            if not target.exists() or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
                return

            ctype, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/save-and-export":
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown endpoint"})
                return

            t0 = time.perf_counter()
            try:
                content_len = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(content_len) if content_len > 0 else b"{}"
                payload = json.loads(raw_body.decode("utf-8"))

                if isinstance(payload.get("layout_overrides"), dict):
                    ov_path = ws_root / "layout_overrides.json"
                    ov_path.write_text(
                        json.dumps(payload["layout_overrides"], ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )

                if isinstance(payload.get("translations_updates"), dict):
                    trans_path = ws_root / "translations_map.json"
                    cur_trans = (
                        json.loads(trans_path.read_text(encoding="utf-8")) if trans_path.exists() else {}
                    )
                    cur_trans.update(payload["translations_updates"])
                    trans_path.write_text(
                        json.dumps(cur_trans, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )

                if isinstance(payload.get("quick_replace"), dict):
                    qr = payload["quick_replace"]
                    apply_quick_replace(
                        ws_root,
                        str(qr.get("old_text", "")),
                        str(qr.get("new_text", "")),
                    )

                cleaned_pdf = ws_root / "cleaned_base.pdf"
                if not cleaned_pdf.exists():
                    state_path = ws_root / "progress.json"
                    if not state_path.exists():
                        raise FileNotFoundError("Missing cleaned_base.pdf and progress.json in workspace.")
                    st = JobState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))
                    cleaned_pdf = clean_pdf_pages(Path(st.input_pdf), ws_root)

                qa_res = render_localized_pages(cleaned_pdf, ws_root, fonts_root)
                target_pdf = _resolve_export_target_for_studio(ws_root)
                exp_res = export_final_pdf(ws_root, target_pdf)
                generate_static_review_html(ws_root)

                elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "elapsed_ms": elapsed_ms,
                        "output_path": exp_res["output_path"],
                        "used_sandbox_fallback": exp_res["used_sandbox_fallback"],
                        "file_size_bytes": exp_res["file_size_bytes"],
                        "flagged_pages": qa_res.get("flagged_pages", []),
                    },
                )
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": str(exc)},
                )

    return ThreadingHTTPServer(("127.0.0.1", int(port)), StudioRequestHandler)


def serve_studio(
    ws_dir: Path,
    fonts_dir: Path,
    port: int = 8765,
    open_browser: bool = False,
) -> None:
    """Start local 0-Token VietSub Review Studio server at http://127.0.0.1:<port>."""
    server = create_studio_server(ws_dir=ws_dir, fonts_dir=fonts_dir, port=port)
    url = f"http://127.0.0.1:{server.server_port}/Review_Studio.html"
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
