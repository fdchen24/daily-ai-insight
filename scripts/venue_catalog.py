"""会议总览：历年 CCF-A（AI 类）会议录用论文的统计与标题级目录。

与 venue_pool.py 的分工：那边是「专栏」，只收 best paper / oral / spotlight，
每天放 3 条；这里是「底账」，把近几年的主会录用论文按会议 × 年份全量记下来，
供统计与检索。两者共用一套 comment 解析（venue.py），口径一致。

为什么只做「近年 + 标题级」：
- 数量大。arXiv 口径下 2024 年 NeurIPS 2,259、ICML 1,167、CVPR 1,305、
  AAAI 739；带摘要收全量，五年就是几十 MB。目录只留标题、作者、
  链接与录用状态，单个分片几百 KB，页面按需拉取；摘要回 arXiv 看。
- 早年（2022 以前）作者很少在 comment 里写录用信息，覆盖率低，存了也误导。
  目录年份在 config/venue.yaml 的 catalog.recent_years（默认最近 5 年，随日历滑动）。

口径与局限：查到的是「arXiv comment 里写了该会录用」的论文，不是官方接收
名单——ICML/CVPR 约一半、AAAI 约三分之一，官方数可在官网核对。IJCAI 已
不在 CCF-A（人工智能）目录，且已从会议表移除，不进目录。分片里同时存
arXiv 查询命中总数（`arxiv_total`）与解析后保留数（`count`），差额来自
workshop、他会提及与解析器判不出的写法；不做补齐，宁可少收也不猜。
"""

from __future__ import annotations

import argparse
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from .common import (
    DATA_DIR,
    HttpClient,
    env,
    iso,
    load_config,
    log,
    read_json,
    setup_logging,
    utcnow,
    write_json,
)
from .venue import parse_venue, status_label
from .venue_pool import API_URL, ATOM, OPENSEARCH, parse_entry

_STATUS_RANK = {"best_paper": 4, "runner_up": 3, "oral": 2,
                "spotlight": 1, "accepted": 0}


# ------------------------------------------------------------ 路径


def catalog_dir() -> Path:
    return DATA_DIR / "venue" / "catalog"


def stats_path() -> Path:
    return DATA_DIR / "venue" / "stats.json"


def _slug(conference: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", conference.lower()).strip("-")


def shard_path(conference: str, year: int) -> Path:
    """分片文件名：`neurips-2024.json`，会议名小写去空格。"""
    return catalog_dir() / f"{_slug(conference)}-{year}.json"


# ------------------------------------------------------------ 检索


def default_years(ccfg: dict) -> tuple[int, int]:
    """默认检索区间：今年往前数 recent_years 年。随日历滑动，跨年不用改配置。"""
    y1 = utcnow().year
    return y1 - int(ccfg.get("recent_years") or 5) + 1, y1


def harvest(*, years: tuple[int, int] | None = None,
            only: list[str] | None = None) -> dict[str, Any]:
    """按会议 × 年份检索并重写目录分片，最后重建统计。"""
    cfg = load_config("venue")
    ccfg = cfg["catalog"]
    hcfg = cfg["harvest"]
    y0, y1 = years or default_years(ccfg)
    page_size = int(ccfg.get("page_size") or 1000)
    max_pages = int(ccfg.get("max_pages") or 4)
    now = utcnow()
    prune(cfg)
    targets = [e for e in cfg["conferences"]
               if e.get("harvest") and e.get("catalog", True)
               and (not only or e["name"] in only)]
    if not targets:
        log.warning("没有可检索的会议（检查 config/venue.yaml 的 harvest 标记）")
        return {"ok": False, "error": "no_conferences"}

    stats: dict[str, Any] = {"requests": 0, "written": 0, "items": 0,
                             "years": [y0, y1], "by_conference": {},
                             "errors": []}
    client = HttpClient(interval=float(hcfg["request_interval_seconds"]),
                        timeout=90.0, max_retries=2)
    try:
        for conf in targets:
            since = max(int(conf.get("since") or y0), y0)
            total = 0
            for year in range(since, y1 + 1):
                if conf.get("biennial") and year % 2 == 0:
                    _drop_stale(conf["name"], year)
                    continue
                query = " OR ".join(f'co:"{q} {year}"'
                                    for q in conf.get("queries") or [])
                shard = _harvest_one(client, conf, year, query, page_size,
                                     max_pages, stats, now)
                if shard is None:
                    continue
                write_json(shard_path(conf["name"], year), shard, indent=None)
                stats["written"] += 1
                total += shard["count"]
                log.info("%s %d：arXiv 命中 %s，收录 %d 条（%s）",
                         conf["name"], year, shard["arxiv_total"],
                         shard["count"], _brief(shard["by_status"]))
            stats["by_conference"][conf["name"]] = total
    finally:
        client.close()

    stats["items"] = sum(stats["by_conference"].values())
    stats["ok"] = not stats["errors"] or bool(stats["items"])
    payload = rebuild_stats()
    stats["stats"] = payload["count"]
    return stats


def _harvest_one(client: HttpClient, conf: dict, year: int, query: str,
                 page_size: int, max_pages: int, stats: dict,
                 now) -> dict[str, Any] | None:
    """检索一个会议的一届，返回分片；一条都没有时返回 None（不覆盖旧分片）。"""
    kept: dict[str, dict] = {}
    raw_total: int | None = None
    for page in range(max_pages):
        nodes, total = _fetch_page(client, query, page * page_size, page_size,
                                   stats)
        if page == 0:
            raw_total = total
        if not nodes:
            break
        for node in nodes:
            parsed = parse_entry(node)
            if not parsed:
                continue
            venue = parse_venue(parsed.get("comment"),
                                parsed.get("journal_ref"))
            # workshop 不计入；comment 里提了别的会（"ICLR 2025 Oral, at
            # NeurIPS 2024 Workshop"）也归不到这一届
            # 检索命中还可能只是引用另一届论文；会议和年份都须与该分片一致。
            if not venue or venue.get("name") != conf["name"] or venue.get("year") != year:
                continue
            if venue.get("status") == "workshop":
                continue
            kept[parsed["id"]] = _catalog_item(parsed, venue)
        if len(nodes) < page_size:
            break

    if not kept:
        log.warning("%s %d：arXiv 命中 %s，但没有可收录的条目，保留旧分片",
                    conf["name"], year, raw_total)
        return None
    items = sorted(kept.values(), key=_item_order, reverse=True)
    return {
        "conference": conf["name"],
        "ccf": conf.get("ccf"),
        "year": year,
        "updated_at": iso(now),
        "arxiv_total": raw_total,
        "count": len(items),
        "by_status": dict(Counter(i["venue"]["status"] for i in items)),
        "items": items,
    }


def _drop_stale(conference: str, year: int) -> None:
    """两年一届的会，偶数年不该有分片；早年误建的空目录顺手删掉。"""
    path = shard_path(conference, year)
    if path.exists():
        path.unlink()
        log.info("删除过期分片：%s（%s 两年一届，%d 年不开会）",
                 path.name, conference, year)


def prune(cfg: dict | None = None) -> None:
    """删掉不在目录配置里的会议分片（会议被移除或 `catalog: false` 时）。

    按文件名前缀比对，不依赖配置里还有没有这条记录——IJCAI 整条移除后，
    它留下的分片也要能被清掉。
    """
    cfg = cfg or load_config("venue")
    allowed = {_slug(e["name"]) for e in cfg["conferences"]
               if e.get("catalog", True)}
    for path in sorted(catalog_dir().glob("*.json")):
        slug = path.name.rsplit("-", 1)[0]
        if slug not in allowed:
            path.unlink()
            log.info("删除不在目录配置里的分片：%s", path.name)


def _fetch_page(client: HttpClient, query: str, start: int, size: int,
                stats: dict) -> tuple[list[ET.Element], int | None]:
    params = {"search_query": query, "start": start, "max_results": size,
              "sortBy": "submittedDate", "sortOrder": "descending"}
    try:
        resp = client.get(API_URL, params=params)
    except Exception as exc:  # 网络与 XML 之外还有 httpx 的各种异常
        stats["errors"].append(f"{query[:60]}: {exc}")
        log.warning("arXiv 检索失败：%s", exc)
        return [], None
    stats["requests"] += 1
    if resp.status_code != 200:
        stats["errors"].append(f"HTTP {resp.status_code}: {query[:60]}")
        log.warning("arXiv 检索 HTTP %s：%s", resp.status_code, query[:80])
        return [], None
    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError as exc:
        stats["errors"].append(f"XML: {exc}")
        return [], None
    total = root.findtext(f"{OPENSEARCH}totalResults")
    return root.findall(f"{ATOM}entry"), int(total) if total else None


def _catalog_item(parsed: dict, venue: dict) -> dict[str, Any]:
    """目录条目：只留浏览需要的字段，不带摘要。"""
    return {
        "id": parsed["id"],
        "arxiv_id": parsed.get("arxiv_id"),
        "title": parsed.get("title"),
        "authors": (parsed.get("authors") or [])[:6],
        "published_at": parsed.get("published_at"),
        "comment": (parsed.get("comment") or "")[:160] or None,
        "primary_category": (parsed.get("categories") or [None])[0],
        "venue": {
            "name": venue.get("name"),
            "year": venue.get("year"),
            "status": venue.get("status"),
        },
        "links": parsed.get("links") or {},
    }


def _item_order(item: dict) -> tuple[int, str]:
    """分片内的顺序：Best Paper → Oral → Spotlight → Accepted，同年内新论文在前。"""
    venue = item.get("venue") or {}
    return (_STATUS_RANK.get(venue.get("status") or "", 0),
            item.get("published_at") or "")


def _brief(by_status: dict) -> str:
    return "、".join(f"{status_label(k)} {v}"
                    for k, v in sorted(by_status.items(),
                                       key=lambda kv: -_STATUS_RANK.get(kv[0], 0)))


# ------------------------------------------------------------ 统计


def rebuild_stats() -> dict[str, Any]:
    """从目录分片重建 stats.json；分片是唯一事实来源，统计不再单独请求。"""
    rows: list[dict[str, Any]] = []
    for path in sorted(catalog_dir().glob("*.json")):
        shard = read_json(path, default=None) or {}
        if not shard.get("conference") or not shard.get("year"):
            continue
        rows.append({
            "conference": shard["conference"],
            "ccf": shard.get("ccf"),
            "year": int(shard["year"]),
            "arxiv_total": shard.get("arxiv_total"),
            "count": int(shard.get("count") or 0),
            "by_status": shard.get("by_status") or {},
            "updated_at": shard.get("updated_at"),
        })
    rows.sort(key=lambda r: (-r["year"], r["conference"]))
    payload = {"updated_at": iso(utcnow()), "count": len(rows), "rows": rows}
    write_json(stats_path(), payload, indent=0)
    log.info("会议总览统计：%d 个会议-年份，合计 %d 条",
             len(rows), sum(r["count"] for r in rows))
    return payload


# ------------------------------------------------------------ 入口


def main() -> int:
    parser = argparse.ArgumentParser(description="会议总览：历年录用论文统计与目录")
    parser.add_argument("--stats", action="store_true",
                        help="只从已有分片重建 stats.json")
    parser.add_argument("--years", nargs=2, type=int, metavar=("FROM", "TO"),
                        help="覆盖检索年份范围")
    parser.add_argument("--conferences", nargs="*", metavar="NAME",
                        help="只检索指定会议，如 --conferences NeurIPS ICML")
    parser.add_argument("--log-level", default=env("DAI_LOG_LEVEL", "INFO"))
    args = parser.parse_args()

    setup_logging(args.log_level)
    started = time.monotonic()
    if args.stats:
        prune()
        rebuild_stats()
        return 0
    stats = harvest(years=tuple(args.years) if args.years else None,
                    only=args.conferences)
    log.info("目录更新完成：%s（%.0fs）", stats, time.monotonic() - started)
    return 0 if stats.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
