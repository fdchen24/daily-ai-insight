"""会议专栏：历年 CCF-A 会议的 best paper / oral / spotlight，日更上线。

数据来源与更新节奏分三层：

1. **周更检索**（`--harvest`）：按 config/venue.yaml 的会议表，逐会议逐年查
   arXiv Search API 的 comment 字段，把作者自己写着 "NeurIPS 2024 (Oral)"
   这类录用说明的论文捞回池子。一次约一百次请求、七八分钟，放在单独的
   workflow（.github/workflows/venue.yml），不占每日采集的 60 分钟。
2. **日更吸收**（`merge_items`）：采集阶段已经抓到的候选里，comment 命中
   best/oral/spotlight 的顺手进池——当天公告的论文不必等一周。
3. **日更上线**（`release`）：每天从池子里取 per_day 条写成一期，落到
   `data/venue/daily/<date>.json` 与 `latest.json`，页面只读 latest。

为什么要"池子 + 日更上线"两层：检索是慢而贵的（百次外部请求），页面要的是
每天都有新鲜内容。池子把两者解耦；release 按 rank 与年份排序，同一篇在
recycle_days 内不重复，池子放完一轮后从最久未推荐的开始回收。

覆盖率的边界（有意不追求全）：不在 arXiv 的论文、comment 里没写报告形式的
论文收不到，best paper 尤其如此——很多获奖在会后公布，作者不会回填。宁可
少收，也不去猜。
"""

from __future__ import annotations

import argparse
import time
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

from .common import (
    DATA_DIR,
    HttpClient,
    announce_date,
    env,
    iso,
    load_config,
    log,
    read_json,
    setup_logging,
    split_arxiv_id,
    utcnow,
    write_json,
)
from .venue import column_eligible, conference_entry, parse_venue, status_label

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
API_URL = "https://export.arxiv.org/api/query"

_EDITION_FIELDS = (
    "id", "arxiv_id", "title", "authors", "abstract", "published_at",
    "comment", "journal_ref", "categories", "links", "venue", "ccf", "source",
)


# ------------------------------------------------------------ 路径与读取


def pool_path():
    return DATA_DIR / "venue" / "pool.json"


def daily_path(batch: date):
    return DATA_DIR / "venue" / "daily" / f"{batch:%Y-%m-%d}.json"


def latest_path():
    return DATA_DIR / "venue" / "latest.json"


def index_path():
    return DATA_DIR / "venue" / "index.json"


def load_pool() -> dict[str, Any]:
    payload = read_json(pool_path(), default={}) or {}
    if not isinstance(payload.get("items"), list):
        payload["items"] = []
    return payload


# ------------------------------------------------------------ 日更吸收


def merge_items(items: list[dict]) -> dict[str, Any]:
    """把当次采集候选里够进专栏的条目并进池子，返回统计。

    只更新元数据，不动 release 记录；已有条目的 venue rank 更高时保留旧的
    （同一篇论文不同版本的 comment 可能从 oral 退回 accepted，高分的那份
    更接近事实）。
    """
    cfg = load_config("venue")["column"]
    now = utcnow()
    pool = load_pool()
    entries = {e["id"]: e for e in pool["items"] if e.get("id")}
    before = len(entries)
    for item in items:
        venue = item.get("venue")
        if not column_eligible(venue):
            continue
        entry = _entry_from_item(item, venue, source="daily", now=now,
                                 chars=int(cfg.get("abstract_chars") or 600))
        _upsert(entries, entry)
    added = len(entries) - before
    if not added:
        return {"added": 0, "pool": len(entries)}
    payload = _shape_pool(entries, now)
    write_json(pool_path(), payload)
    log.info("会议池吸收 %d 条新条目，共 %d 条", added, payload["count"])
    return {"added": added, "pool": payload["count"]}


# ------------------------------------------------------------ 周更检索


def harvest(*, years: tuple[int, int] | None = None,
            only: list[str] | None = None) -> dict[str, Any]:
    """按会议 × 年份检索 arXiv comment，把 best/oral/spotlight 收进池子。"""
    cfg = load_config("venue")
    hcfg = cfg["harvest"]
    y0, y1 = years or (int(hcfg["years"][0]), int(hcfg["years"][1]))
    page_size = int(hcfg["page_size"])
    max_pages = int(hcfg["max_pages"])
    status_query = _status_query(cfg)
    targets = [e for e in cfg["conferences"]
               if e.get("harvest") and (not only or e["name"] in only)]
    if not targets:
        log.warning("没有可检索的会议（检查 config/venue.yaml 的 harvest 标记）")
        return {"ok": False, "error": "no_conferences"}

    stats: dict[str, Any] = {"requests": 0, "entries": 0, "kept": 0,
                             "by_conference": {}, "years": [y0, y1],
                             "errors": []}
    now = utcnow()
    entries: dict[str, dict] = {}
    client = HttpClient(interval=float(hcfg["request_interval_seconds"]),
                        timeout=60.0, max_retries=2)
    try:
        for conf in targets:
            since = max(int(conf.get("since") or y0), y0)
            kept = 0
            for year in range(since, y1 + 1):
                if conf.get("biennial") and year % 2 == 0:
                    continue
                query = _query(conf, year, status_query)
                for page in range(max_pages):
                    nodes = fetch_entries(client, query, page * page_size, page_size,
                                   stats)
                    if not nodes:
                        break
                    for node in nodes:
                        parsed = parse_entry(node)
                        if not parsed:
                            continue
                        venue = parse_venue(parsed.get("comment"),
                                            parsed.get("journal_ref"))
                        if (not column_eligible(venue) or venue["name"] != conf["name"]
                                or venue.get("year") != year):
                            continue
                        entry = _entry_from_item(parsed, venue,
                                                 source="harvest", now=now,
                                                 chars=int(cfg["column"].get("abstract_chars") or 600))
                        entries[entry["id"]] = entry
                        kept += 1
                    if len(nodes) < page_size:
                        break
            cap = int(hcfg["per_conference_cap"])
            same = [e for e in entries.values() if e["venue"]["name"] == conf["name"]]
            if len(same) > cap:
                keep = {e["id"] for e in sorted(same, key=_priority,
                                                reverse=True)[:cap]}
                drop = {e["id"] for e in same} - keep
                entries = {k: v for k, v in entries.items() if k not in drop}
            stats["by_conference"][conf["name"]] = min(kept, cap)
            log.info("%s：检索到 %d 条（上限 %d）", conf["name"], kept, cap)
    finally:
        client.close()

    stats["entries"] = len(entries)
    stats["kept"] = len(entries)
    stats["ok"] = not stats["errors"] or bool(entries)

    pool = load_pool()
    merged = {e["id"]: e for e in pool["items"] if e.get("id")}
    for entry in entries.values():
        _upsert(merged, entry)
    payload = _shape_pool(merged, now)
    # 空结果不覆盖旧池：一次网络故障不该把专栏清空
    if entries:
        write_json(pool_path(), payload)
        stats["pool"] = payload["count"]
        log.info("会议池更新：本次 %d 条，池内共 %d 条", len(entries),
                 payload["count"])
    else:
        stats["pool"] = len(merged)
        log.warning("本次检索没有新条目，保留原池 %d 条", payload["count"])
    return stats


def _query(conf: dict, year: int, status_query: str) -> str:
    titles = " OR ".join(f'co:"{q} {year}"' for q in conf.get("queries") or [])
    return f"({titles}) AND {status_query}"


def _status_query(cfg: dict) -> str:
    """把 best/spotlight/oral 的关键词组拼成 arXiv 的 OR 查询。

    不按列别分开查：一次查回 ~160 条，状态由本地解析器判，避免每个会议每年
    发三次请求。
    """
    phrases: list[str] = []
    for status in ("best_paper", "spotlight", "oral"):
        for keyword in cfg["status_keywords"].get(status) or []:
            phrases.append(f'co:"{keyword}"')
    return "(" + " OR ".join(phrases) + ")"


def fetch_entries(client: HttpClient, query: str, start: int, size: int,
           stats: dict) -> list[ET.Element]:
    params = {"search_query": query, "start": start, "max_results": size,
              "sortBy": "submittedDate", "sortOrder": "descending"}
    try:
        resp = client.get(API_URL, params=params)
    except Exception as exc:  # SourceError 之外还有 XML 等意外
        stats["errors"].append(f"{query[:60]}: {exc}")
        log.warning("arXiv 检索失败：%s", exc)
        return []
    stats["requests"] += 1
    if resp.status_code != 200:
        stats["errors"].append(f"HTTP {resp.status_code}: {query[:60]}")
        log.warning("arXiv 检索 HTTP %s：%s", resp.status_code, query[:80])
        return []
    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError as exc:
        stats["errors"].append(f"XML: {exc}")
        return []
    return root.findall(f"{ATOM}entry")


# ------------------------------------------------------------ 日更上线


def release(batch: date, *, per_day: int | None = None,
            dry_run: bool = False) -> dict[str, Any] | None:
    """生成 batch 当天的会议专栏期次；同一天重跑返回原期，不换内容。"""
    cfg = load_config("venue")["column"]
    per_day = int(per_day or cfg["per_day"])
    existing = read_json(daily_path(batch), default=None)
    if existing and existing.get("items"):
        log.info("会议专栏 %s 已上线（%d 条），重跑不换内容",
                 batch, len(existing["items"]))
        if not dry_run:
            _write_latest(existing)
        return existing

    pool = load_pool()
    # 池子里可能留着配置调整前的条目（比如会议已从配置移除后的旧记录）：
    # 投放时再按当前配置筛一遍，配置一改就立即生效，不用等下次 harvest
    entries = [e for e in pool["items"]
               if e.get("id") and column_eligible(e.get("venue"))]
    if not entries:
        log.warning("会议池为空，本期不投放（先跑 scripts.venue_pool --harvest）")
        return None

    now = utcnow()
    recycle_days = int(cfg["recycle_days"])
    cutoff = (now - timedelta(days=recycle_days)).date().isoformat()
    fresh = [e for e in entries
             if not e.get("last_released") or e["last_released"] < cutoff]
    chosen = sorted(fresh, key=_priority, reverse=True)[:per_day]
    if len(chosen) < per_day:
        # 池子放完一轮：从最久未推荐的开始回收，避免栏目停在最老的几条
        taken = {e["id"] for e in chosen}
        rest = sorted((e for e in entries if e["id"] not in taken),
                      key=lambda e: (e.get("last_released") or "", _priority(e)))
        chosen.extend(rest[:per_day - len(chosen)])

    items = [{k: e.get(k) for k in _EDITION_FIELDS} for e in chosen]
    payload = {
        "batch": batch.isoformat(),
        "released_at": iso(now),
        "count": len(items),
        "per_day": per_day,
        "items": items,
    }
    if dry_run:
        log.info("dry-run：会议专栏 %s 会投放 %d 条：%s", batch,
                 len(items), [e["title"][:40] for e in items])
        return payload

    for entry in chosen:
        entry["last_released"] = batch.isoformat()
        entry["release_count"] = int(entry.get("release_count") or 0) + 1
    write_json(pool_path(), _shape_pool({e["id"]: e for e in entries}, now))
    write_json(daily_path(batch), payload)
    _write_latest(payload)
    _write_index(batch, payload, now)
    log.info("会议专栏 %s 上线 %d 条：%s", batch, len(items),
             "、".join(f"{e['venue']['name']} {status_label(e['venue']['status'])}"
                       for e in items))
    return payload


def _write_latest(payload: dict) -> None:
    write_json(latest_path(), payload)


def _write_index(batch: date, payload: dict, now: datetime) -> None:
    index = read_json(index_path(), default={}) or {}
    editions = {e.get("date"): e for e in index.get("editions") or []
                if e.get("date")}
    editions[batch.isoformat()] = {
        "date": batch.isoformat(),
        "count": payload["count"],
        "statuses": dict(Counter(e["venue"]["status"] for e in payload["items"])),
    }
    rows = sorted(editions.values(), key=lambda e: e["date"], reverse=True)[:200]
    write_json(index_path(), {"updated_at": iso(now), "editions": rows})


# ------------------------------------------------------------ 条目与池子


def _entry_from_item(item: dict, venue: dict, *, source: str,
                     now: datetime, chars: int) -> dict[str, Any]:
    meta = conference_entry(venue.get("name"))
    return {
        "id": item.get("id") or f"arxiv-{item.get('arxiv_id')}",
        "arxiv_id": item.get("arxiv_id"),
        "title": item.get("title"),
        "authors": (item.get("authors") or [])[:12],
        "abstract": (item.get("abstract") or "")[:chars],
        "published_at": item.get("published_at"),
        "updated_at": item.get("updated_at"),
        "comment": (item.get("comment") or "")[:300] or None,
        "journal_ref": item.get("journal_ref"),
        "categories": item.get("categories") or [],
        "links": item.get("links") or {},
        "venue": venue,
        "ccf": venue.get("ccf") or meta.get("ccf"),
        "source": source,
        "first_seen": iso(now),
        "last_seen": iso(now),
        "last_released": None,
        "release_count": 0,
    }


def _upsert(entries: dict[str, dict], entry: dict) -> None:
    old = entries.get(entry["id"])
    if not old:
        entries[entry["id"]] = entry
        return
    entry["first_seen"] = old.get("first_seen") or entry["first_seen"]
    entry["last_released"] = old.get("last_released")
    entry["release_count"] = int(old.get("release_count") or 0)
    old_rank = int((old.get("venue") or {}).get("rank") or 0)
    if old_rank >= int(entry["venue"].get("rank") or 0):
        entry["venue"] = old["venue"]
        entry["ccf"] = old.get("ccf") or entry["ccf"]
        entry["comment"] = old.get("comment") or entry["comment"]
    entries[entry["id"]] = entry


def _shape_pool(entries: dict[str, dict], now: datetime) -> dict[str, Any]:
    cfg = load_config("venue")["column"]
    rows = [e for e in entries.values() if column_eligible(e.get("venue"))]
    rows.sort(key=_priority, reverse=True)
    rows = rows[:int(cfg["max_items"])]
    return {
        "updated_at": iso(now),
        "count": len(rows),
        "by_status": dict(Counter(e["venue"]["status"] for e in rows)),
        "items": rows,
    }


def _priority(entry: dict) -> tuple[int, int, str]:
    venue = entry.get("venue") or {}
    return (int(venue.get("rank") or 0), int(venue.get("year") or 0),
            entry.get("published_at") or "")


def parse_entry(node: ET.Element) -> dict[str, Any] | None:
    raw_id = node.findtext(f"{ATOM}id") or ""
    arxiv_id, _ = split_arxiv_id(raw_id)
    if not arxiv_id:
        return None
    links: dict[str, str] = {}
    for link in node.findall(f"{ATOM}link"):
        if link.get("rel") == "alternate":
            links["paper"] = link.get("href")
        elif link.get("title") == "pdf":
            links["pdf"] = link.get("href")
    links.setdefault("paper", f"https://arxiv.org/abs/{arxiv_id}")
    links.setdefault("pdf", f"https://arxiv.org/pdf/{arxiv_id}")
    return {
        "id": f"arxiv-{arxiv_id}",
        "arxiv_id": arxiv_id,
        "title": " ".join((node.findtext(f"{ATOM}title") or "").split()),
        "authors": [a.findtext(f"{ATOM}name") or ""
                    for a in node.findall(f"{ATOM}author")],
        "abstract": " ".join((node.findtext(f"{ATOM}summary") or "").split()),
        "published_at": node.findtext(f"{ATOM}published"),
        "updated_at": node.findtext(f"{ATOM}updated"),
        "comment": node.findtext(f"{ARXIV}comment"),
        "journal_ref": node.findtext(f"{ARXIV}journal_ref"),
        "categories": [c.get("term") for c in node.findall(f"{ATOM}category")
                       if c.get("term")],
        "links": links,
    }


# ------------------------------------------------------------ 入口


def main() -> int:
    parser = argparse.ArgumentParser(description="会议专栏：检索与日更上线")
    parser.add_argument("--harvest", action="store_true",
                        help="按 config/venue.yaml 检索历年 CCF-A oral/spotlight/best paper")
    parser.add_argument("--release", action="store_true",
                        help="生成指定日期的栏目期次（默认动作）")
    parser.add_argument("--date", help="期次日期 YYYY-MM-DD，默认当期")
    parser.add_argument("--years", nargs=2, type=int, metavar=("FROM", "TO"),
                        help="覆盖检索年份范围")
    parser.add_argument("--conferences", nargs="*", metavar="NAME",
                        help="只检索指定会议，如 --conferences NeurIPS ICML")
    parser.add_argument("--per-day", type=int, help="覆盖当天投放条数")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--log-level", default=env("DAI_LOG_LEVEL", "INFO"))
    args = parser.parse_args()

    setup_logging(args.log_level)
    started = time.monotonic()
    if args.harvest:
        stats = harvest(years=tuple(args.years) if args.years else None,
                        only=args.conferences)
        log.info("检索完成：%s（%.0fs）", stats, time.monotonic() - started)
    if args.release or not args.harvest:
        batch = announce_date(args.date)
        release(batch, per_day=args.per_day, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
