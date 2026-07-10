# -*- coding: utf-8 -*-
"""
文献检索 + 企业微信群推送（纯标准库，无需 pip 安装）。

- 检索：Europe PMC（参考 scientific-discover 的 literature-review/search.py）。
- 推送：企业微信群机器人 webhook（参考 spiderly 的 dispatch/notify.py）。

被 server.py 调用，也可单独运行自测：
  python lit.py "glp-1 obesity" --since 2026
"""
import os
import re
import sys
import json
import time
import datetime
import urllib.parse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
UA = {"User-Agent": "lit-search/1.0"}
TIMEOUT = 30

# 研究类型粗分类（参考 search.py 的 DESIGN）
DESIGN = [
    ("meta-analysis", r"meta-?analysis|systematic review"),
    ("RCT", r"randomi[sz]ed|randomised controlled|double-?blind|placebo-?controlled"),
    ("cohort", r"cohort|prospective|longitudinal"),
    ("case-control", r"case-?control"),
    ("cross-sectional", r"cross-?sectional|survey"),
    ("review", r"\breview\b|narrative review"),
    ("case-report", r"case report|case series"),
    ("preclinical", r"mice|mouse|in vitro|in vivo|rat\b|cell line"),
]


def classify(text):
    t = (text or "").lower()
    for name, pat in DESIGN:
        if re.search(pat, t):
            return name
    return "other"


def strip_html(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _get_json(url, params):
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(url + "?" + q, headers=UA)
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                time.sleep(2 * (attempt + 1))
                last = e
                continue
            raise
        except Exception as e:
            last = e
            time.sleep(1 * (attempt + 1))
    if last:
        raise last
    return {}


def search(query, limit=40, since=None):
    """检索 Europe PMC，since=年份则只取该年及以后（配合 year 过滤实现"今年"）。
    返回去重后的文献列表（dict）。"""
    q = query.strip()
    if since:
        q += f" AND (FIRST_PDATE:[{since}-01-01 TO 3000-12-31])"
    out, seen, cursor = [], set(), "*"
    while len(out) < limit:
        d = _get_json(EPMC, {
            "query": q, "format": "json",
            "pageSize": min(100, limit - len(out)),
            "cursorMark": cursor, "resultType": "core",
        })
        batch = d.get("resultList", {}).get("result", [])
        if not batch:
            break
        for rec in batch:
            key = rec.get("doi") or rec.get("pmid") or rec.get("id")
            if not key or key in seen:
                continue
            seen.add(key)
            abstract = strip_html(rec.get("abstractText") or "")
            doi = rec.get("doi", "") or ""
            jrn = rec.get("journalInfo", {}).get("journal", {}) or {}
            # issn/essn 用于向 OpenAlex 查影响力指数（参考 main 分支 impactfactor.py）
            issn = (jrn.get("issn") or jrn.get("essn") or "").strip().upper()
            out.append({
                "id": key,
                "title": (rec.get("title") or "").strip().rstrip("."),
                "authors": (rec.get("authorString") or "").strip(),
                "year": str(rec.get("pubYear", "") or ""),
                "journal": jrn.get("title", "") or "",
                "issn": issn,
                "journal_impact": None,   # 由 enrich_impact 回填
                "design": classify(f"{rec.get('title','')} {abstract}"),
                "doi": doi,
                "pmid": rec.get("pmid", "") or "",
                "cites": rec.get("citedByCount", 0) or 0,
                "abstract": abstract,
                "abstract_zh": "",        # 由 translate 回填（中文翻译）
                "abstract_conclusion": "",  # 由 translate 回填（一句话核心结论）
                "url": (f"https://doi.org/{doi}" if doi
                        else (f"https://europepmc.org/article/MED/{rec.get('pmid')}"
                              if rec.get("pmid") else "")),
            })
        nxt = d.get("nextCursorMark")
        if not nxt or nxt == cursor:
            break
        cursor = nxt
        time.sleep(0.34)

    def _int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0
    out.sort(key=lambda x: (_int(x["year"]), _int(x["cites"])), reverse=True)
    return out


def search_this_year(query, limit=20):
    """按需求：筛选"今年"的文献，并按被引数从高到低排名。"""
    year = datetime.date.today().year
    rows = search(query, limit=limit, since=year)
    rows = [r for r in rows if r["year"] == str(year)]
    rows.sort(key=lambda r: int(r.get("cites") or 0), reverse=True)
    return rows


# ---------- 期刊影响力富集（参考 main 分支 backend/app/impactfactor.py）----------
# 用 OpenAlex 的 summary_stats.2yr_mean_citedness（近2年篇均被引）作"影响力指数"，
# 免费、无需 key、与检索源同源，规避 Clarivate 官方 IF 版权。非官方 IF，仅近似。
_OPENALEX = "https://api.openalex.org/sources"
_IF_CACHE = {}   # issn(大写) -> 影响力指数 | None（None=查过但无数据，避免重复查）


def _fetch_impact_chunk(issns, email=""):
    params = {"filter": "issn:" + "|".join(issns),
              "select": "id,issn_l,issn,summary_stats",
              "per_page": str(len(issns))}
    if email:
        params["mailto"] = email
    out = {}
    try:
        d = _get_json(_OPENALEX, params)
        for s in d.get("results", []) or []:
            raw = (s.get("summary_stats") or {}).get("2yr_mean_citedness")
            impact = round(float(raw), 2) if raw else None
            for k in {s.get("issn_l"), *(s.get("issn") or [])}:
                if k:
                    out[str(k).strip().upper()] = impact
    except Exception:
        pass
    return out


def enrich_impact(papers, email=""):
    """就地给每篇文献补 journal_impact（影响力指数）。返回命中篇数。"""
    need = sorted({p["issn"] for p in papers
                   if p.get("issn") and p["issn"] not in _IF_CACHE})
    for i in range(0, len(need), 40):
        _IF_CACHE.update(_fetch_impact_chunk(need[i:i + 40], email))
    for issn in need:
        _IF_CACHE.setdefault(issn, None)   # 查过没返回的标 None
    hit = 0
    for p in papers:
        val = _IF_CACHE.get(p["issn"]) if p.get("issn") else None
        p["journal_impact"] = val
        if val is not None:
            hit += 1
    return hit


def filter_by_impact(papers, min_impact=0.0, include_unknown=False):
    """按最低影响力指数过滤。min_impact<=0 时不过滤。
    include_unknown=True 时保留 journal_impact 未知（None）的文献。"""
    if not min_impact or min_impact <= 0:
        return papers
    out = []
    for p in papers:
        v = p.get("journal_impact")
        if v is None:
            if include_unknown:
                out.append(p)
        elif v >= min_impact:
            out.append(p)
    return out


# ---------- LLM 翻译 + 核心结论（OpenAI 格式 API，key/base/model 可配置）----------
_TC_SYS = (
    "你是专业医学/科研文献助手。用户给你一段英文摘要，请完成两件事：\n"
    "1) 把摘要准确、通顺地翻译成简体中文，保留专业术语；\n"
    "2) 提炼一句话核心结论（中文，点明这项研究的主要发现或意义，简短有力）。\n"
    "严格按下面两行格式输出，不要输出任何多余内容、解释或引号：\n"
    "翻译：<中文翻译>\n核心结论：<一句话核心结论>"
)


def _llm_chat(base_url, api_key, model, text, system="", timeout=60):
    base = (base_url or "").strip().rstrip("/")
    if not base:
        base = "https://api.openai.com/v1"
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    # api_key / base_url 必须是 ASCII：占位符含中文会在 HTTP 头里报 latin-1 编码错误。
    for label, val in (("API Key", api_key), ("base_url", base)):
        try:
            (val or "").encode("ascii")
        except UnicodeEncodeError:
            raise ValueError(
                f"LLM {label} 含中文/非法字符（多半是没替换占位符）。"
                "请在 config.json 的 llm 段或页面「⚙️ 接口配置」里填真实值。")
    payload = {
        "model": model or "gpt-4o-mini",
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system or "你是专业翻译。"},
            {"role": "user", "content": text},
        ],
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return (d["choices"][0]["message"]["content"] or "").strip()


def _parse_tc(content):
    """把 LLM 输出解析成 {translation, conclusion}。容错：无标记时整段当译文。"""
    s = (content or "").strip()
    conclusion = ""
    m = re.search(r"核心结论[:：]\s*(.+)$", s, re.S)
    if m:
        conclusion = m.group(1).strip()
        s = s[:m.start()].strip()
    m2 = re.search(r"翻译[:：]\s*(.+)$", s, re.S)
    translation = m2.group(1).strip() if m2 else s
    return {"translation": translation, "conclusion": conclusion}


def test_llm(base_url, api_key, model):
    """测 LLM 是否连通：发一条极短请求。连通返回模型回复片段，失败抛异常。"""
    if not api_key:
        raise ValueError("未配置 LLM API Key（config.json 的 llm.api_key 或页面填写）")
    reply = _llm_chat(base_url, api_key, model, "ping",
                      system="用户只是在测试连通，请只回复两个字：正常", timeout=20)
    return (reply or "").strip()[:60]


def translate_items(items, base_url, api_key, model, workers=5):
    """items: [{id, text}]。并发翻译+提炼结论，返回 {id: {translation, conclusion}}。缺 key 抛错。"""
    if not api_key:
        raise ValueError("未配置 LLM API Key（config.json 的 llm.api_key 或页面填写）")
    from concurrent.futures import ThreadPoolExecutor
    result, errors = {}, []
    empty = {"translation": "", "conclusion": ""}

    def one(it):
        txt = (it.get("text") or "").strip()
        if not txt:
            return it.get("id"), dict(empty)
        try:
            return it.get("id"), _parse_tc(
                _llm_chat(base_url, api_key, model, txt, system=_TC_SYS, timeout=120))
        except Exception as e:
            errors.append(str(e))
            return it.get("id"), dict(empty)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as ex:
        for pid, obj in ex.map(one, items):
            result[pid] = obj
    if errors and not any(v.get("translation") for v in result.values()):
        raise RuntimeError("翻译失败：" + errors[0])
    return result


# ---------- 企业微信群推送（参考 spiderly/dispatch/notify.py）----------
def _post_wecom(webhook, payload):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def post_markdown(webhook, markdown):
    res = _post_wecom(webhook, {"msgtype": "markdown",
                                "markdown": {"content": markdown}})
    if res.get("errcode") != 0:
        raise RuntimeError(f"企微推送失败: {res}")
    return True


def _clip(s, n):
    s = strip_html(s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"


def build_markdown(items, keyword=""):
    """把勾选的文献列成美化后的企微 markdown 正文。
    每篇含：标题、期刊/年份/IF、作者、摘要、翻译、核心结论；顶部含关键词。"""
    today = datetime.date.today()
    head_lines = ["# 📚 Niuma LitPusher · 文献推送"]
    if keyword:
        head_lines.append(
            f"> 🔑 关键词：<font color=\"warning\">{keyword}</font>"
            f"　｜　共 <font color=\"info\">{len(items)}</font> 篇　｜　{today}")
    else:
        head_lines.append(f"> 共 <font color=\"info\">{len(items)}</font> 篇　｜　{today}")
    head = "\n".join(head_lines) + "\n"

    blocks = []
    for i, it in enumerate(items, 1):
        title = it.get("title") or "(无标题)"
        url = it.get("url") or ""
        title_md = f"[{title}]({url})" if url else title
        imp = it.get("journal_impact")
        imp_s = f"IF {imp}" if imp is not None else ""
        meta = " · ".join(x for x in (
            it.get("journal"), str(it.get("year") or ""),
            imp_s, it.get("design")) if x)
        au = _clip(it.get("authors") or "", 70)
        en = _clip(it.get("abstract") or "", 180)
        zh = _clip(it.get("abstract_zh") or "", 220)
        concl = _clip(it.get("abstract_conclusion") or "", 160)

        lines = [f"**{i}. {title_md}**"]
        if meta:
            lines.append(f"> <font color=\"info\">{meta}</font>")
        if au:
            lines.append(f"> <font color=\"comment\">👤 {au}</font>")
        if en:
            lines.append(f"> 📄 **摘要**：{en}")
        if zh:
            lines.append(f"> 🌐 **翻译**：{zh}")
        if concl:
            lines.append(f"> 💡 **核心结论**：<font color=\"warning\">{concl}</font>")
        if not en and not zh:
            lines.append("> <font color=\"comment\">（无摘要）</font>")
        blocks.append("\n".join(lines))
    return head, blocks


def push(webhook, items, keyword=""):
    """分片推送（企微 markdown 单条 ~4096 字节上限）。返回发送条数。"""
    webhook = (webhook or "").strip()
    if not webhook or ("webhook/send" not in webhook.lower()
                       and "qyapi.weixin.qq.com" not in webhook.lower()):
        raise ValueError("webhook 无效，请在 config.json 或页面填写企业微信群机器人地址")
    # 真实 webhook 全是 ASCII；若含中文/非 ASCII，多半是占位符 KEY 没替换，
    # 直接发会在 urllib 里报 'ascii' codec 错误，这里提前拦下给清晰提示。
    try:
        webhook.encode("ascii")
    except UnicodeEncodeError:
        raise ValueError(
            "webhook 里含中文/非法字符（多半是没替换占位符 KEY）。请把 config.json 的 "
            "wecom_webhook 改成真实群机器人地址：企业微信群→设置→群机器人→添加→复制 Webhook；"
            "末尾 key= 后应是一串英文数字，不含中文。")
    head, blocks = build_markdown(items, keyword)
    buf, size, chunks = [head], len(head.encode("utf-8")), []
    for b in blocks:
        bs = len(b.encode("utf-8")) + 2
        if size + bs > 3500 and len(buf) > 1:
            chunks.append("\n\n".join(buf))
            buf, size = [head], len(head.encode("utf-8"))
        buf.append(b)
        size += bs
    chunks.append("\n\n".join(buf))
    for i, c in enumerate(chunks):
        post_markdown(webhook, c)
        if (i + 1) < len(chunks):
            time.sleep(2)
    return len(chunks)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--since", type=int)
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()
    rows = (search_this_year(args.query, args.limit) if not args.since
            else search(args.query, args.limit, args.since))
    enrich_impact(rows)
    print(f"命中 {len(rows)} 篇：")
    for r in rows:
        imp = r["journal_impact"]
        print(f"- [{r['year']}] IF={imp}  {r['title']} ({r['journal']})")
