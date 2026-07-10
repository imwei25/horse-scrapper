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
                "abstract_zh": "",        # 由 translate 回填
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


# ---------- LLM 翻译（OpenAI 格式 API，key/base/model 可配置）----------
def _llm_chat(base_url, api_key, model, text, timeout=60):
    base = (base_url or "").strip().rstrip("/")
    if not base:
        base = "https://api.openai.com/v1"
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    payload = {
        "model": model or "gpt-4o-mini",
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content":
             "你是专业医学/科研文献翻译。把用户给的英文摘要准确、通顺地翻译成简体中文，"
             "保留专业术语，直接输出译文，不要加任何解释、前后缀或引号。"},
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


def translate_items(items, base_url, api_key, model, workers=5):
    """items: [{id, text}]。并发翻译，返回 {id: 中文译文}。缺 key 抛错。"""
    if not api_key:
        raise ValueError("未配置 LLM API Key（config.json 的 llm.api_key 或页面填写）")
    from concurrent.futures import ThreadPoolExecutor
    result, errors = {}, []

    def one(it):
        txt = (it.get("text") or "").strip()
        if not txt:
            return it.get("id"), ""
        try:
            return it.get("id"), _llm_chat(base_url, api_key, model, txt)
        except Exception as e:
            errors.append(str(e))
            return it.get("id"), ""

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as ex:
        for pid, zh in ex.map(one, items):
            result[pid] = zh
    if errors and not any(result.values()):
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


def build_markdown(items, keyword=""):
    """把勾选的文献列成企微 markdown 正文。"""
    today = datetime.date.today()
    head = (f"# 📚 文献推送 · 共 {len(items)} 篇\n"
            + (f"<font color=\"comment\">关键词：{keyword} · {today}</font>\n"
               if keyword else f"<font color=\"comment\">{today}</font>\n"))
    blocks = []
    for i, it in enumerate(items, 1):
        title = it.get("title") or "(无标题)"
        url = it.get("url") or ""
        title_md = f"[{title}]({url})" if url else title
        au = it.get("authors") or ""
        au = (au[:80] + "…") if len(au) > 80 else au
        imp = it.get("journal_impact")
        imp_s = f"影响力{imp}" if imp is not None else ""
        meta = " ｜ ".join(x for x in (
            it.get("journal"), str(it.get("year") or ""),
            imp_s, it.get("design")) if x)
        # 优先用中文译文（有就用译文），否则原文摘要
        abstract = strip_html(it.get("abstract_zh") or it.get("abstract") or "")
        if len(abstract) > 300:
            abstract = abstract[:300].rstrip() + "…"
        line = (f"**{i}. {title_md}**\n"
                + (f"> <font color=\"comment\">{au}</font>\n" if au else "")
                + (f"> <font color=\"info\">{meta}</font>\n" if meta else "")
                + (f"> {abstract}" if abstract else "> （无摘要）"))
        blocks.append(line)
    return head, blocks


def push(webhook, items, keyword=""):
    """分片推送（企微 markdown 单条 ~4096 字节上限）。返回发送条数。"""
    if not webhook or "key=" not in webhook.lower() and "webhook/send" not in webhook.lower():
        raise ValueError("webhook 无效，请在 config.json 填写企业微信群机器人地址")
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
