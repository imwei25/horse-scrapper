# -*- coding: utf-8 -*-
"""
文献检索 + 企业微信群推送（纯标准库，无需 pip 安装）。

- 检索：Europe PMC + OpenAlex 两源合并、跨源去重（DOI / PMID / 标题）。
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
OPENALEX_WORKS = "https://api.openalex.org/works"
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


def _since_date(since):
    """把 since 归一化成 YYYY-MM-DD 起始日：
    - 年份（int 或 4 位字符串）-> 该年 1 月 1 日；
    - 已是 YYYY-MM-DD 的字符串 -> 原样返回（供"最近 N 天"用）。"""
    if not since:
        return None
    s = str(since).strip()
    if re.fullmatch(r"\d{4}", s):
        return f"{s}-01-01"
    return s


def _blank_record(key):
    """统一的文献记录骨架，两源共用，保证字段一致、便于合并。"""
    return {
        "id": key,
        "title": "", "authors": "", "year": "", "journal": "",
        "issn": "",
        "journal_impact": None,      # 由 enrich_impact 回填
        "design": "other",
        "doi": "", "pmid": "", "cites": 0,
        "abstract": "",
        "abstract_zh": "",           # 由 translate 回填（中文翻译）
        "abstract_conclusion": "",   # 由 translate 回填（一句话核心结论）
        "url": "",
        "source": "",                # 命中来源：europepmc / openalex / 两者
    }


def _search_epmc(query, limit=40, since=None, issns=None):
    """检索 Europe PMC，since=年份则只取该年及以后；issns 给定则只在这些期刊内检索。"""
    q = query.strip()
    if issns:
        clause = "(" + " OR ".join(f'ISSN:"{i}"' for i in issns) + ")"
        q = f"({q}) AND {clause}"
    sd = _since_date(since)
    if sd:
        q += f" AND (FIRST_PDATE:[{sd} TO 3000-12-31])"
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
            p = _blank_record(key)
            p.update({
                "title": (rec.get("title") or "").strip().rstrip("."),
                "authors": (rec.get("authorString") or "").strip(),
                "year": str(rec.get("pubYear", "") or ""),
                "journal": jrn.get("title", "") or "",
                "issn": issn,
                "design": classify(f"{rec.get('title','')} {abstract}"),
                "doi": doi,
                "pmid": rec.get("pmid", "") or "",
                "cites": rec.get("citedByCount", 0) or 0,
                "abstract": abstract,
                "url": (f"https://doi.org/{doi}" if doi
                        else (f"https://europepmc.org/article/MED/{rec.get('pmid')}"
                              if rec.get("pmid") else "")),
                "source": "europepmc",
            })
            out.append(p)
        nxt = d.get("nextCursorMark")
        if not nxt or nxt == cursor:
            break
        cursor = nxt
        time.sleep(0.34)
    return out


def _oa_abstract(inv):
    """OpenAlex 摘要以 inverted index 存储，按词位置还原成正文。"""
    if not inv:
        return ""
    words = []
    for w, idxs in inv.items():
        for i in idxs:
            words.append((i, w))
    words.sort(key=lambda x: x[0])
    return strip_html(" ".join(w for _, w in words))


def _search_openalex(query, limit=40, since=None, email=""):
    """检索 OpenAlex works，since=年份则只取该年及以后。返回源内去重的列表。"""
    out, seen, cursor = [], set(), "*"
    select = ("id,doi,title,display_name,publication_year,authorships,"
              "primary_location,ids,cited_by_count,abstract_inverted_index")
    while len(out) < limit:
        params = {
            "search": query.strip(),
            "per_page": str(min(200, limit - len(out))),
            "cursor": cursor,
            "select": select,
        }
        sd = _since_date(since)
        if sd:
            params["filter"] = f"from_publication_date:{sd}"
        if email:
            params["mailto"] = email
        d = _get_json(OPENALEX_WORKS, params)
        batch = d.get("results", []) or []
        if not batch:
            break
        for rec in batch:
            doi = _norm_doi(rec.get("doi"))
            ids = rec.get("ids") or {}
            m = re.search(r"(\d+)", str(ids.get("pmid") or ""))
            pmid = m.group(1) if m else ""
            key = doi or pmid or rec.get("id") or ""
            if not key or key in seen:
                continue
            seen.add(key)
            abstract = _oa_abstract(rec.get("abstract_inverted_index"))
            src = (rec.get("primary_location") or {}).get("source") or {}
            issn = (src.get("issn_l") or "").strip().upper()
            if not issn:
                lst = src.get("issn") or []
                issn = (lst[0] if lst else "").strip().upper()
            authors = ", ".join(
                (a.get("author") or {}).get("display_name", "")
                for a in (rec.get("authorships") or []) if a.get("author"))
            title = (rec.get("title") or rec.get("display_name")
                     or "").strip().rstrip(".")
            p = _blank_record(key)
            p.update({
                "title": title,
                "authors": authors.strip(),
                "year": str(rec.get("publication_year") or ""),
                "journal": src.get("display_name", "") or "",
                "issn": issn,
                "design": classify(f"{title} {abstract}"),
                "doi": doi,
                "pmid": pmid,
                "cites": rec.get("cited_by_count", 0) or 0,
                "abstract": abstract,
                "url": (f"https://doi.org/{doi}" if doi
                        else (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}" if pmid
                              else rec.get("id", "") or "")),
                "source": "openalex",
            })
            out.append(p)
        cursor = (d.get("meta") or {}).get("next_cursor")
        if not cursor:
            break
        time.sleep(0.1)
    return out


def _norm_doi(doi):
    d = (doi or "").strip().lower()
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", d)


def _norm_title(t):
    """标题归一化：去标签、转小写、去掉所有空白与标点，跨脚本可用。"""
    t = re.sub(r"<[^>]+>", "", (t or "")).lower()
    return re.sub(r"[\s\W_]+", "", t, flags=re.UNICODE)


def _merge_records(dst, src):
    """把 src 的信息并入 dst（同一篇文献的两源命中）：取更全的字段。"""
    if len(src.get("abstract") or "") > len(dst.get("abstract") or ""):
        dst["abstract"] = src["abstract"]
    for f in ("title", "authors", "year", "journal", "issn", "doi", "pmid", "url"):
        if not (dst.get(f) or "").strip() and (src.get(f) or "").strip():
            dst[f] = src[f]
    dst["cites"] = max(int(dst.get("cites") or 0), int(src.get("cites") or 0))
    if dst.get("design") in (None, "", "other") \
            and src.get("design") not in (None, "", "other"):
        dst["design"] = src["design"]
    srcs = {x for x in (dst.get("source", ""), src.get("source", "")) if x}
    dst["source"] = "+".join(sorted(srcs))
    return dst


def _dedup_merge(papers):
    """跨源去重合并：按 归一化DOI → PMID → 归一化标题 依次判重，命中即合并。"""
    by_doi, by_pmid, by_title = {}, {}, {}
    result = []

    def register(p):
        d = _norm_doi(p.get("doi"))
        if d:
            by_doi[d] = p
        pm = (p.get("pmid") or "").strip()
        if pm:
            by_pmid[pm] = p
        t = _norm_title(p.get("title"))
        if t:
            by_title[t] = p

    for p in papers:
        d = _norm_doi(p.get("doi"))
        pm = (p.get("pmid") or "").strip()
        t = _norm_title(p.get("title"))
        ex = None
        if d and d in by_doi:
            ex = by_doi[d]
        elif pm and pm in by_pmid:
            ex = by_pmid[pm]
        elif t and t in by_title:
            ex = by_title[t]
        if ex is None:
            result.append(p)
            register(p)
        else:
            _merge_records(ex, p)
            register(ex)   # 合并后可能补上了 doi/pmid，重新登记指向存活记录
    return result


# 高影响力期刊白名单（ISSN），来自同目录 high_impact_journals.json，可自行增删。
_HI_PATH = os.path.join(HERE, "high_impact_journals.json")
_HI_ISSNS = None


def hi_issns():
    """返回白名单期刊的 ISSN 集合（大写）。文件缺失/损坏则返回空集。"""
    global _HI_ISSNS
    if _HI_ISSNS is None:
        s = set()
        try:
            data = json.load(open(_HI_PATH, encoding="utf-8"))
            for j in data.get("journals", []):
                for i in j.get("issns", []):
                    if i:
                        s.add(str(i).strip().upper())
        except Exception:
            pass
        _HI_ISSNS = s
    return _HI_ISSNS


def search(query, limit=40, since=None, email="", top_journals=False):
    """并查 Europe PMC + OpenAlex 两源，跨源去重合并后按 年份→被引 排序。
    since=年份则只取该年及以后（配合 year 过滤实现"今年"）。任一源失败不影响另一源。
    top_journals=True 时只在高影响力期刊白名单内检索（EPMC 按 ISSN 源头限定，
    OpenAlex 结果按同一 ISSN 集本地过滤）。"""
    issns = sorted(hi_issns()) if top_journals else None
    epmc, oa = [], []
    try:
        epmc = _search_epmc(query, limit=limit, since=since, issns=issns)
    except Exception:
        epmc = []
    try:
        oa = _search_openalex(query, limit=limit, since=since, email=email)
    except Exception:
        oa = []
    if issns:
        wl = set(issns)
        oa = [r for r in oa if (r.get("issn") or "").upper() in wl]
    merged = _dedup_merge(epmc + oa)

    def _int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0
    merged.sort(key=lambda x: (_int(x["year"]), _int(x["cites"])), reverse=True)
    return merged[:limit]


def search_recent(query, limit=20, days=None, email="", by_impact=True,
                  pool_factor=3, top_journals=False):
    """按时间窗检索并排名。

    days>0 —— 只取最近 N 天（发表日 >= 今天-N 天），如 7 / 30 / 90；
    days 为 None/0 —— 退回"今年"（本自然年，并按 pubYear 二次过滤，排除去年
        线上先行、今年才被收录的条目）。

    by_impact=True（默认）——影响力优先抓取：先抓 limit*pool_factor 的更大候选池，
        富集期刊影响力因子后按 影响力因子→被引 排序，取前 limit。这样高 IF 期刊的
        论文即使相关度排名靠后，也能被"捞"进结果，实现"优先高影响力期刊"。
    by_impact=False——仅按被引数排名（不额外富集 IF、不扩池）。
    email 用于 OpenAlex 礼貌池（可留空）。"""
    today = datetime.date.today()
    if days and int(days) > 0:
        since = (today - datetime.timedelta(days=int(days))).isoformat()
        year_filter = None      # 已按精确日期卡窗，无需再按年过滤
    else:
        since = today.year
        year_filter = str(today.year)

    def _year_ok(rows):
        return [r for r in rows if r["year"] == year_filter] if year_filter else rows

    if not by_impact:
        rows = _year_ok(search(query, limit=limit, since=since, email=email,
                               top_journals=top_journals))
        rows.sort(key=lambda r: int(r.get("cites") or 0), reverse=True)
        return rows
    pool = max(limit, min(limit * max(1, pool_factor), 200))
    rows = _year_ok(search(query, limit=pool, since=since, email=email,
                           top_journals=top_journals))
    enrich_impact(rows, email=email)   # 就地回填 journal_impact
    rows.sort(key=lambda r: (
        r.get("journal_impact") if r.get("journal_impact") is not None else -1.0,
        int(r.get("cites") or 0)), reverse=True)
    return rows[:limit]


def search_this_year(query, limit=20, email="", by_impact=True, pool_factor=3,
                     top_journals=False):
    """筛选"今年"的文献并排名（= search_recent 的 days=None 特例）。"""
    return search_recent(query, limit=limit, days=None, email=email,
                         by_impact=by_impact, pool_factor=pool_factor,
                         top_journals=top_journals)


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


def filter_by_impact(papers, min_impact=0.0):
    """按最低影响力指数过滤。min_impact<=0 时不过滤。
    影响力未知（journal_impact 为 None）一律按 0 处理——min_impact>0 时会被滤除。"""
    if not min_impact or min_impact <= 0:
        return papers
    return [p for p in papers
            if (p.get("journal_impact") or 0.0) >= min_impact]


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


def _clean(s):
    """去 HTML 标签 + 压平空白，但不做长度截断（摘要/翻译/结论用）。"""
    return strip_html(s or "").strip()


def _chunk_by_bytes(text, limit=3500):
    """把长 markdown 按 UTF-8 字节上限切成多条（企微单条上限约 4096 字节）。
    优先在换行处断开；单行超限时按字符安全硬切，绝不切断多字节字符。"""
    chunks, buf, size = [], [], 0

    def flush():
        nonlocal buf, size
        if buf:
            chunks.append("\n".join(buf))
            buf, size = [], 0

    for ln in text.split("\n"):
        lb = len(ln.encode("utf-8"))
        if lb > limit:                      # 单行本身超限：先冲掉已攒的，再按字符硬切
            flush()
            cur, csize = "", 0
            for ch in ln:
                cbs = len(ch.encode("utf-8"))
                if csize + cbs > limit:
                    chunks.append(cur)
                    cur, csize = ch, cbs
                else:
                    cur += ch
                    csize += cbs
            if cur:
                buf, size = [cur], csize
            continue
        add = lb + (1 if buf else 0)         # +1 为换行连接符
        if buf and size + add > limit:
            flush()
            add = lb
        buf.append(ln)
        size += add
    flush()
    return chunks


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
        au = _clip(it.get("authors") or "", 120)   # 作者列表适度截断（非正文重点）
        en = _clean(it.get("abstract") or "")        # 摘要：完整，不截断
        zh = _clean(it.get("abstract_zh") or "")     # 翻译：完整，不截断
        concl = _clean(it.get("abstract_conclusion") or "")  # 核心结论：完整，不截断

        lines = [f"**{i}. {title_md}**"]
        if meta:
            lines.append(f"> <font color=\"info\">{meta}</font>")
        if au:
            lines.append(f"> <font color=\"comment\">👤 {au}</font>")
        # 只推翻译 + 核心结论，不推英文原文摘要
        if zh:
            lines.append(f"> 🌐 **翻译**：{zh}")
        if concl:
            lines.append(f"> 💡 **核心结论**：<font color=\"warning\">{concl}</font>")
        if not zh and not concl:
            # 兜底：翻译/结论都没有（未翻译成功）时，退回原文摘要，避免空条目
            lines.append(f"> 📄 **摘要**：{en}" if en
                         else "> <font color=\"comment\">（无翻译）</font>")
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
    # 完整正文（摘要不截断）：按字节切成多条，单篇过长会自动跨多条发送。
    full = head.rstrip("\n") + "\n\n" + "\n\n".join(blocks)
    chunks = _chunk_by_bytes(full, 3500)
    for i, c in enumerate(chunks):
        post_markdown(webhook, c)
        if (i + 1) < len(chunks):
            time.sleep(3)   # 低于企微 20 条/分钟限制
    return len(chunks)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--since", type=int, help="起始年份（与 --days 二选一）")
    ap.add_argument("--days", type=int, help="最近 N 天，如 7/30/90")
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()
    if args.days:
        rows = search_recent(args.query, args.limit, days=args.days)
    elif args.since:
        rows = search(args.query, args.limit, args.since)
    else:
        rows = search_this_year(args.query, args.limit)
    enrich_impact(rows)
    print(f"命中 {len(rows)} 篇：")
    for r in rows:
        imp = r["journal_impact"]
        print(f"- [{r['year']}] IF={imp}  {r['title']} ({r['journal']})")
