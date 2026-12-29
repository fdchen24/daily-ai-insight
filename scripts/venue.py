"""会议录用识别：从 arXiv 的 comment / journal_ref 读出会议与报告形式。

arXiv 的 `comment` 是作者自己写的一句话（"Accepted at NeurIPS 2024 (Oral)"），
比 OpenAlex 之类的第三方库及时得多——当天 01:00 UTC 公告的论文，OpenAlex
往往还没建好记录，comment 里已经写着录用信息了。`journal_ref` 是期刊/会议
正式出处，作为 comment 的补充。

识别结果（`item["venue"]`）有三处用途：
1. 进 impact 维度参与初筛（filter.py），rank 与 HF 点赞、引用数、仓库星标
   一起取最大值，不重复计分；
2. 进 L1 提示词（rank.py 把它渲染成一行 `venue=`），模型据此判断是否已过
   同行评审；
3. 累积成「会议」专栏（scripts/venue_pool.py）：历年 CCF-A 会议的
   best paper / oral / spotlight，每天从池子里放几条上线。

分档的两个判断：
- **best paper > oral > spotlight**：best paper 每年个位数，oral 约 5–10%，
  spotlight 约 10–15%，越稀少说明越好。
- **workshop 一律压低**：workshop 的 oral 门槛远低于主会，候选池里
  "AutoMLR Workshop (oral)" 这类比主会 oral 还多，混进专栏会稀释价值。

识别只做保守判定：comment 里没有会议名也没有录用关键词时返回 None，不猜。
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from .common import load_config, utcnow

STATUS_LABEL = {
    "best_paper": "Best Paper",
    "runner_up": "Runner-up",
    "oral": "Oral",
    "spotlight": "Spotlight",
    "accepted": "Accepted",
    "workshop": "Workshop",
}

# workshop 的三种常见写法：workshop 单词、会议缩写加 W（CVPRW）、"AI4CC@CVPR"
# 这种挂在主会名前的 workshop 名。workshop 文章一律不计入，识别得越全越好。
_CONF_W_RE = re.compile(
    r"(?<![a-z0-9])(?:neurips|nips|icml|iclr|cvpr|iccv|eccv|aaai|ijcai|acl|"
    r"emnlp|naacl|kdd|sigir)w(?![a-z])")
# 年份常紧跟缩写（"DL4C@ICML2026"、"CVPRW2024"），所以只挡字母不挡数字
_AT_CONF_RE = re.compile(
    r"[a-z0-9]+@(?:neurips|nips|icml|iclr|cvpr|iccv|eccv|aaai|ijcai|acl|"
    r"emnlp|naacl|kdd|sigir)(?![a-z])")

# 状态关键词的判断顺序只用于建表；真正的判定看关键词离会议名有多远
# （见 _match_status）——一条 comment 可能同时提到主会与 workshop。
_STATUS_ORDER = ("best_paper", "runner_up", "spotlight", "oral",
                 "workshop", "accepted")

# "nominated for best paper"、"Best Paper Finalist" 只是入围，不是获奖；把它从
# best_paper 里摘掉，退回到可用的报告形式（通常 comment 里还写着 oral）。
_NOMINATION_RE = re.compile(
    r"(?:nomina(?:ted|tion|tee)|candidate|finalist)[^.;]{0,30}best paper|"
    r"best paper[^.;]{0,25}(?:nomina(?:ted|tion|tee)|candidate|finalist)")

_YEAR_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d|\.\d)")
_AFTER_NAME = re.compile(r"^[\s,@:'’()\-–]*(20\d{2})(?!\d|\.\d)")
_SHORT_YEAR_RE = re.compile(
    r"^\s*(['’\-–]?)\s*(\d{2})(?!\w|\.\d|\s*(?:%|pages?\b|figures?\b|tables?\b))")
_TEMPLATE_RE = re.compile(r"^\s*20\d{2}\s+(?:format|template|manuscript style)\b")
_REFERENCE_RE = re.compile(
    r"\b(?:a parallel (?:work|paper)\b[^.;]{0,240}|"
    r"compar(?:es?|ed|ing) with (?:the )?related\s+|"
    r"rejoinder to [^.;]{0,80}discussion of [^.;]{0,40})$")
_BASELINE_RE = re.compile(r"^\s*20\d{2}\)\s+as\s+(?:\w+\s+){0,2}baseline\b")


def _venue_mentions(text: str, pattern: re.Pattern):
    """排版模板、比较基线和引用的其他论文均不能用来判定本篇的录用年份。"""
    for mention in pattern.finditer(text):
        tail = text[mention.end():mention.end() + 70]
        if _TEMPLATE_RE.match(tail) or _BASELINE_RE.match(tail):
            continue
        if _REFERENCE_RE.search(text[max(0, mention.start() - 280):mention.start()]):
            continue
        yield mention


def parse_venue(comment: str | None,
                journal_ref: str | None = None) -> dict[str, Any] | None:
    """从 comment / journal_ref 解析会议录用，无法判定时返回 None。

    返回 `{"name", "year", "status", "rank", "ccf", "raw"}`。`name` 是配置里
    的标准会议名（如 NeurIPS），不是原始写法。
    """
    text = " ".join(part.strip() for part in (comment, journal_ref)
                    if part and part.strip())
    if not text:
        return None

    rules = _rules()
    lowered = text.lower()
    name, match, _ = _match_conference(lowered, rules)
    forced_workshop = False
    if name is None:
        # "CVPRW"、"NeurIPSW" 这种把 workshop 写进缩写的，主会别名匹配不到
        name, match = _match_workshop_conference(lowered, rules)
        forced_workshop = name is not None
    if name is None:
        # 没有可识别的会议/期刊名：journal_ref 只当作"已正式发表"，不够进专栏；
        # "CoRR"/"arXiv" 是 arXiv 自己的占位引用，不算发表
        return _result(None, None, "accepted", rules, text) \
            if _real_journal(journal_ref) else None

    # "AI Magazine (AAAI), 2023" 是期刊署名，不能拿期刊年份给会议分届。
    if name == "AAAI" and re.search(r"\bai magazine\s*\(\s*$", lowered[:match.start()]):
        return _result(None, None, "accepted", rules, text)

    status = "workshop" if forced_workshop else _match_status(lowered, match, rules)
    if status is None:
        # 只写了会议名、没写报告形式：多数情况是"已录用"，但 "Under review
        # at NeurIPS 2024" 这类必须排除
        if _has_negative(lowered, rules):
            return None
        status = "accepted"
    return _result(name, match, status, rules, text)


def _result(name: str | None, match: re.Match | None, status: str,
            rules: dict, text: str) -> dict[str, Any]:
    return {
        "name": name,
        "year": _match_year(text.lower(), match, name),
        "status": status,
        "rank": rules["ranks"].get(status, 0),
        "ccf": (rules["by_name"].get(name) or {}).get("ccf") if name else None,
        "raw": text[:200],
    }


def _real_journal(journal_ref: str | None) -> bool:
    if not journal_ref or not journal_ref.strip():
        return False
    return not re.search(r"\bcorr\b|arxiv", journal_ref, re.IGNORECASE)


def status_label(status: str | None) -> str:
    return STATUS_LABEL.get(status or "", "")


def column_eligible(venue: dict[str, Any] | None) -> bool:
    """该录用信息够不够进「会议」专栏。

    三个条件缺一不可：状态是 best/oral/spotlight、会议名识别出来了、该会议
    在配置里 `harvest: true`（默认只收 CCF-A）。workshop、只写 accepted 的、
    以及 ICLR/EMNLP 这类非 CCF-A 的都不进。
    """
    if not venue:
        return False
    rules = _rules()
    return (venue.get("status") in rules["column_statuses"]
            and bool(venue.get("name"))
            and venue["name"] in rules["harvestable"])


def conference_entry(name: str | None) -> dict[str, Any]:
    """按标准名取会议配置（含 ccf、queries、since），找不到返回空字典。"""
    if not name:
        return {}
    return _rules()["by_name"].get(name) or {}


# ------------------------------------------------------------ 内部


@lru_cache(maxsize=1)
def _rules() -> dict[str, Any]:
    cfg = load_config("venue")
    name_patterns = {e["name"]: [_pattern(alias) for alias in e["aliases"]]
                     for e in cfg["conferences"]}
    return {
        "ranks": {k: int(v) for k, v in cfg["status_ranks"].items()},
        "status_patterns": {
            status: [_pattern(kw) for kw in cfg["status_keywords"].get(status) or []]
            for status in _STATUS_ORDER
        },
        "name_patterns": name_patterns,
        "conferences": [
            (entry["name"], name_patterns[entry["name"]], entry)
            for entry in cfg["conferences"]
        ],
        "by_name": {entry["name"]: entry for entry in cfg["conferences"]},
        # 检索词 → 标准名，供 CVPRW 这类把 workshop 缩进会议名的写法回落用
        "query_names": {str(q).lower(): entry["name"]
                        for entry in cfg["conferences"]
                        for q in entry.get("queries") or []},
        "negative_patterns": [_pattern(kw)
                              for kw in cfg.get("negative_keywords") or []],
        "workshop_markers": [
            *[_pattern(kw) for kw in cfg["status_keywords"].get("workshop") or []],
            _CONF_W_RE, _AT_CONF_RE,
        ],
        "column_statuses": set(cfg["column_statuses"]),
        # 只有 harvest: true 的会议才进专栏；ICLR/EMNLP 等仍参与信号识别
        "harvestable": {entry["name"] for entry in cfg["conferences"]
                        if entry.get("harvest")},
    }


def _pattern(text: str) -> re.Pattern:
    """词边界按字母数字判，兼容 "camera-ready" 这类带连字符的关键词。

    不用 `\\b`：`\\b` 在连字符与字母之间也算边界，`camera-ready` 会被
    `camera` 与 `ready` 各自命中；反过来 `co:` 里的 "nips" 又可能命中
    "snips"。这里统一用"前后不是字母数字"。
    """
    return re.compile(r"(?<![a-z0-9])" + re.escape(text.lower())
                      + r"(?![a-z0-9])")


def _match_status(text: str, mention: re.Match | None,
                  rules: dict) -> str | None:
    """取离会议名最近的状态关键词，并排除 workshop 文章。

    一条 comment 常同时提到主会与 workshop（"NeurIPS 2024 (Oral), and at
    the X Workshop"），也有把 workshop 写在前面（"NeurIPS 2024 Workshops:
    ... (Best Paper)"）。按距离判：workshop 比 best/oral/spotlight 更近时
    算 workshop 的成果，否则算主会。`accepted` 只在没有更具体的报告形式时
    才采用——"Accepted at NeurIPS 2024 (Oral)" 里 accepted 离得更近，但
    oral 才是有效信息。

    workshop 文章一律返回 `workshop`：不进「会议」专栏，rank 也是 0。
    """
    anchor = mention.start() if mention is not None else 0
    distances: dict[str, int] = {}
    lengths: dict[str, int] = {}
    positions: dict[str, int] = {}
    for status, patterns in rules["status_patterns"].items():
        for pattern in patterns:
            for found in pattern.finditer(text):
                distance = abs(found.start() - anchor)
                length = found.end() - found.start()
                # 同一起点取更长的关键词："best paper runner-up" 胜过 "best paper"
                better = (status not in distances
                          or distance < distances[status]
                          or (distance == distances[status]
                              and length > lengths.get(status, 0)))
                if better:
                    distances[status] = distance
                    lengths[status] = length
                    positions[status] = found.start()

    # 同距离时先取更具体的头衔（"best paper runner-up" 胜过 "best paper"）
    forms = {status: distances[status]
             for status in ("runner_up", "best_paper", "spotlight", "oral")
             if status in distances}
    if "best_paper" in forms and _NOMINATION_RE.search(text):
        forms.pop("best_paper")
    if forms:
        status = min(forms, key=forms.get)
        if _in_workshop(text, mention, positions[status], forms[status], rules):
            # "Accepted by NeurIPS 2026; Best Paper of DL4C@ICML2026"：头衔是
            # workshop 的，但主会录用仍然成立，别把整条丢掉
            if ("accepted" in distances
                    and not _in_workshop(text, mention, positions["accepted"],
                                         distances["accepted"], rules)):
                return "accepted"
            return "workshop"
        return status
    if "workshop" in distances:
        return "workshop"
    # 没有任何报告形式关键词，但会议名本身是 "AI4CC@CVPR" 这种 workshop
    # 写法（"runner-up of AI4CC@CVPR"）：成果属于 workshop，不能落成 accepted
    if mention is not None and text[max(0, mention.start() - 1):
                                   mention.start()] == "@":
        return "workshop"
    if "accepted" in distances:
        return "accepted"
    return None


def _in_workshop(text: str, mention: re.Match | None, pos: int,
                 form_distance: int, rules: dict) -> bool:
    """报告形式的头衔是不是 workshop 的。

    三种判据，任一命中即算：
    1. 头衔所在的标点从句里出现 workshop 标记（"Best paper of CVPRW AICC"、
       "runner-up of AI4CC@CVPR"）——从句按逗号/分号/括号切开，避免把
       "Oral), and at the X Workshop" 误判成 workshop；
    2. workshop 标记离会议名比头衔更近（"NeurIPS 2024 Workshop (Oral)"）；
    3. 会议名本身带 @ 前缀（workshop 名的常见写法）。
    """
    # 从句按逗号/分号/括号切开。窗口取 240 字符：workshop 名偶尔写得很长
    # （"Best Paper Award at NeurIPS 2022 Progress and Challenges in Building
    # Trustworthy Embodied AI Workshop"），80 字符会在见到 Workshop 前截断
    tail = re.split(r"[,.;，。；|()]", text[pos:pos + 240], maxsplit=1)[0]
    markers = rules["workshop_markers"]
    if any(pattern.search(tail) for pattern in markers):
        return True
    anchor = mention.start() if mention is not None else 0
    # 会议名前同一句里就写着 workshop（"appeared at the workshop on Causal
    # Representation Learning at NeurIPS 2024 (oral)"）：报告形式是 workshop
    # 给的。按句号/分号切，避免把上一句的 "NeurIPS 2024 (Oral). Also at the
    # X Workshop" 误判成 workshop
    head = re.split(r"[.;，。；|]", text[:anchor])[-1]
    if any(pattern.search(head) for pattern in markers):
        return True
    # 头衔在会议名前、workshop 名跟在会议名后（"Best Paper at ACL 2023
    # ... (NLRSE) workshop"）：workshop 限定的是会议提到的那一届，头衔属 workshop。
    # 会议名与 workshop 之间出现逗号/句号就不算——那是另一句里的别的工作坊
    if mention is not None:
        for pattern in markers:
            for found in pattern.finditer(text):
                if not (pos < mention.start() < found.start()):
                    continue
                gap = text[mention.end():found.start()]
                # 逗号放行（"Best Paper at ACL 2023, NLP Reasoning Workshop"），
                # 句号/分号仍算另起一句（"NeurIPS 2024 (Oral). Also at the X
                # Workshop" 的 workshop 与会名无关）
                if not re.search(r"[.;，。；|]", gap):
                    return True
    distances = [abs(found.start() - anchor)
                 for pattern in markers for found in pattern.finditer(text)]
    if distances and min(distances) < form_distance:
        return True
    return bool(mention and text[max(0, mention.start() - 1):mention.start()] == "@")


def _has_negative(text: str, rules: dict) -> bool:
    return any(p.search(text) for p in rules["negative_patterns"])


def _match_conference(text: str,
                      rules: dict) -> tuple[str | None, re.Match | None, dict]:
    """取正文里最靠前的会议名。

    不能按配置顺序取：一条 comment 可能先写 "ICLR 2025 Oral" 再附带
    "at the NeurIPS 2024 Workshop"，按配置顺序会误判成 NeurIPS。
    """
    best: tuple[int, str, re.Match, dict] | None = None
    for name, patterns, entry in rules["conferences"]:
        for pattern in patterns:
            match = next(_venue_mentions(text, pattern), None)
            if match and (best is None or match.start() < best[0]):
                best = (match.start(), name, match, entry)
    if best is None:
        return None, None, {}
    _, name, match, entry = best
    return name, match, entry


def _match_workshop_conference(text: str,
                               rules: dict) -> tuple[str | None, re.Match | None]:
    """识别 "CVPRW"、"NeurIPSW" 这类缩写里带 W 的 workshop 会议名。

    只在主会别名一个都没匹配上时调用。返回标准名（CVPR）与匹配位置，调用方
    据此把状态定成 workshop——这类写法虽然含主会名，但成果属于 workshop，
    一律不计入，也不能因为缩写像主会就当成主会录用。
    """
    best: tuple[int, str, re.Match] | None = None
    for match in _CONF_W_RE.finditer(text):
        name = rules["query_names"].get(match.group(0)[:-1])
        if name and (best is None or match.start() < best[0]):
            best = (match.start(), name, match)
    if best is None:
        return None, None
    return best[1], best[2]


def _match_year(text: str, match: re.Match | None, name: str | None) -> int | None:
    """同一会议可能先写全称、卷号，再在括号内标明缩写和实际年份。"""
    # 年末可能已经公布下一届录用。超过下一年的数字不能作为录用年份。
    latest = utcnow().year + 1
    if match is not None and name:
        patterns = _rules()["name_patterns"][name]
        mentions = sorted((m for pattern in patterns for m in _venue_mentions(text, pattern)),
                          key=lambda m: m.start())
        short_year = None
        for mention in mentions:
            tail = text[mention.end():]
            year = _AFTER_NAME.match(tail)
            if year:
                value = int(year.group(1))
                return value if value <= latest else None
            # 只允许缩写带两位年份。全称后面的 31、35 等通常是论文集卷号。
            if " " not in mention.group() and short_year is None:
                short = _SHORT_YEAR_RE.match(tail)
                if short:
                    value = 2000 + int(short.group(2))
                    if short.group(1) and value <= latest:
                        return value
                    if 2020 <= value <= latest:
                        short_year = value
        before = re.search(r"(?<!\d)(20\d{2})\s*$", text[:match.start()])
        if before and int(before.group(1)) <= latest:
            return int(before.group(1))
        if short_year is not None:
            return short_year
    # 只有唯一明确的年份时才回退，避免误取别的论文或会议的年份。
    years = {int(y) for y in _YEAR_RE.findall(text) if int(y) <= latest}
    return next(iter(years)) if len(years) == 1 else None
