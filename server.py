# -*- coding: utf-8 -*-
"""
lit-search 本地服务：静态页 + 两个接口。
  GET  /                 前端页面
  POST /api/search       {keyword, limit}  -> 检索今年文献
  POST /api/push         {webhook?, keyword, items:[...]} -> 推送到企微群

启动：python server.py   然后浏览器打开 http://127.0.0.1:8760
"""
import os
import json
import datetime
import webbrowser
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import lit

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8760
CONFIG_PATH = os.path.join(HERE, "config.json")


def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{datetime.datetime.now():%H:%M:%S}] " + (fmt % args))

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/api/config":
            cfg = load_config()
            llm = cfg.get("llm", {}) or {}
            self._send(200, {"has_webhook": bool(cfg.get("wecom_webhook", "")),
                             "has_llm": bool(llm.get("api_key", "")),
                             "llm_model": llm.get("model", "") or "",
                             "year": datetime.date.today().year})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            if self.path == "/api/search":
                body = self._read_json()
                kw = (body.get("keyword") or "").strip()
                limit = int(body.get("limit") or 40)
                if not kw:
                    return self._send(400, {"error": "请输入关键词"})
                try:
                    min_if = float(body.get("min_impact") or 0)
                except (TypeError, ValueError):
                    min_if = 0.0
                include_unknown = bool(body.get("include_unknown_if", True))
                rows = lit.search_this_year(kw, limit=limit)
                total = len(rows)
                cfg = load_config()
                email = (cfg.get("llm", {}) or {}).get("mailto", "") or ""
                lit.enrich_impact(rows, email=email)   # 回填 journal_impact
                # 按影响力因子从大到小排序（未知的排最后，被引数作次级）
                rows.sort(key=lambda r: (
                    r.get("journal_impact") if r.get("journal_impact") is not None else -1.0,
                    int(r.get("cites") or 0)), reverse=True)
                if min_if > 0:
                    rows = lit.filter_by_impact(rows, min_if, include_unknown)
                self._send(200, {"year": datetime.date.today().year,
                                 "count": len(rows), "total": total,
                                 "min_impact": min_if, "items": rows})
            elif self.path == "/api/push":
                body = self._read_json()
                items = body.get("items") or []
                if not items:
                    return self._send(400, {"error": "未勾选任何文献"})
                cfg = load_config()
                webhook = (body.get("webhook") or cfg.get("wecom_webhook") or "").strip()
                if not webhook:
                    return self._send(400, {"error": "未配置企微 webhook（config.json 或页面填写）"})
                n = lit.push(webhook, items, keyword=body.get("keyword", ""))
                self._send(200, {"ok": True, "chunks": n, "count": len(items)})
            elif self.path == "/api/translate":
                body = self._read_json()
                items = body.get("items") or []   # [{id, text}]
                if not items:
                    return self._send(400, {"error": "无可翻译内容"})
                cfg = load_config()
                llm = cfg.get("llm", {}) or {}
                # 页面填写的覆盖 config.json
                base = (body.get("base_url") or llm.get("base_url") or "").strip()
                key = (body.get("api_key") or llm.get("api_key") or "").strip()
                model = (body.get("model") or llm.get("model") or "").strip()
                out = lit.translate_items(items, base, key, model)
                self._send(200, {"ok": True, "translations": out})
            elif self.path == "/api/test_llm":
                body = self._read_json()
                cfg = load_config()
                llm = cfg.get("llm", {}) or {}
                base = (body.get("base_url") or llm.get("base_url") or "").strip()
                key = (body.get("api_key") or llm.get("api_key") or "").strip()
                model = (body.get("model") or llm.get("model") or "").strip()
                reply = lit.test_llm(base, key, model)
                self._send(200, {"ok": True, "model": model or "gpt-4o-mini",
                                 "reply": reply})
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(500, {"error": str(e)})


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"lit-search 已启动 -> {url}  (Ctrl+C 停止)")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        srv.shutdown()


if __name__ == "__main__":
    main()
