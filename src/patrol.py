#!/usr/bin/env python3
"""
中文世界每日全景信息早报 V6（3天跨日去重 × 跨源共振硬指标 × 导语直抓防脑补 × 稀缺S级 × 有话才评）

V6 四大核心进化：
1. 近 3 天跨日记忆与去重：
   自动读取《经济会议台账.md》近 3 个历史日期的已推标题；已推过且无实质新进展的旧闻一律跳过；
   有重大新进展的标 [续进] 且只写增量变化，告别连续三天看同一条热搜。
2. 客观「跨源共振度」+ 严格 S 级稀缺：
   代码先计算同一事件在多少不同信源/平台同步出现（如“跨4源共振”），作为硬量化依据；
   严格收紧 S 级（≥88分，每日通常 0—2 条、上限 3 条），每条附透明得分依据。
3. 轻量并发抓取官网导语 + 反脑补硬红线：
   并发提取人民日报、联合早报、澎湃、中国政府网等高优条目的真实导语（<4秒），
   严禁模型凭记忆编造候选池未出现的具体数字/人名，严禁把两件无关事硬拼成一条。
4. 「有干货才评，没必要就留白」：
   允许 note 留空，彻底消除为了填格子硬挤出来的“彰显了/体现了/释放出”公文套话。
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import requests

BJT = timezone(timedelta(hours=8))
REPO_ROOT = Path(__file__).resolve().parent.parent
LEDGER_PATH = REPO_ROOT / "经济会议台账.md"

DEFAULT_MODEL_CHAIN = [
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
]

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    )
}

AUTHORITATIVE_OVERSEAS = (
    "联合早报", "BBC", "纽约时报", "紐約時報", "Reuters", "Bloomberg",
    "Financial Times", "FT", "Wall Street Journal", "WSJ", "CNBC",
    "South China Morning Post", "SCMP", "香港01", "RFI", "美国之音", "日经",
)

REVIEW_DATES = {
    (12, 20): "review_cewc",
    (3, 10): "review_npc_report",
    (3, 15): "review_budget",
}

PANORAMA_SCOPE = """
【全景覆盖范围（四大维度同等重视）】
1. 顶层政治、人事与思想文化导向：中央会议、最高层重要论述（经济/党建/文艺/外交等）、省部级及以上重要人事变动及海外政情分析/传闻、反腐大案。
2. 宏观经济、财税金融与产业科技：宏观数据（CPI/PPI/外贸/社零）、财税与地方债/不良资产、楼市股市与居民储蓄偏好、头部企业与AI/制造动向。
3. 国际地缘博弈与全球华人重大事件：中美/中欧/周边经贸外交博弈；引发国内外及全球华人强烈反响的重大安全/社会事件及美日政界/侨界反响。
4. 全网社媒热榜（微博/知乎/抖音/头条/百度/澎湃/小红书破圈）：真正破圈的公共议题（反腐、就业招考公平、民生治理、金融消费体感、科技商业爆款）。
唯一坚决剔除：纯明星八卦绯闻、普通体育比赛比分、穿搭美食广告、常规外交礼节贺电。
""".strip()

SCORING_RUBRIC = """
【透明 100 分量化分级标准（严格执行 S 级稀缺制）】
五维权重：重要性/层级(30) + 跨源共振与公共热度(25) + 信息增量与特殊性(20) + 现实/政治影响(15) + 事实硬实度(10)。
- **S级（88—100分，严格稀缺：全篇通常 0—2 条，绝不超过 3 条！）**：
  仅授予“改变政治/经济/外交大局的一级会议或罕见高层人事、重大宏观硬数据发布、或跨多平台引爆且引发高层/外交介入的超级突发事件”。严禁给普通解读、次生跟进报道或单家机构报告打 S 级！
- **A级（74—87分）**：高价值重点动态、重要官媒/早报深度报道、部委规章、多平台高热公共议题。
- **B+级（65—73分）**：值得顺带知晓的补充观察信号。
- **< 65分**：直接淘汰。
""".strip()

HARD_CONSTRAINTS = """
【六条铁律（违反任何一条均为失职）】
1. **跨日去重与[续进]机制**：认真核对下方【近3天已推送历史清单】。已经推过的旧事件，若今天**没有实质新进展**（新表态、新数据、新调查结果、新动作），**必须跳过不重推**；若确有实质新进展，标题必须以 `[续进]` 开头，且只写今天新增的变化，绝不复述旧闻。
2. **一件事一条，严禁硬拼**：绝对禁止把两件不相关的事件强行塞进同一条卡片（例如“欧盟贸易工具”和“释放学者”绝不能拼成一条）。
3. **零脑补铁律（严防幻觉）**：只能写候选池标题和【导语/摘要】里**确切出现**的事实、人名与数字！候选池没出现的具体金额、名单、百分比或原话，**绝对不许凭训练记忆自行补全**，拿不准的细节宁可不写。
4. **有干货才写短评，没必要就留空**：`note` 字段允许为空字符串 `""`！只有当你能点破关键背景、内外温差、利益博弈或边界提示（如局部个案勿外推）时才写 1 句真干货（≤55字）；若事实本身已足够清楚，直接留空 `""`，严禁为了填格子写“体现了决心/彰显了零容忍/释放了清晰导向/引发广泛关注/不仅需要更需/是一把双刃剑/行稳致远”等 AI 官腔废话！
5. **先事实、后短评；有关联才关联**：严格按 JSON 顺序先列完三大板块事实，最后才写开篇 `synthesis_sections`（最多 2—3 条短观察，总字数 ≤320 字）。只串联真有内在因果/逻辑联系的事件，彼此无关的独立热点绝不硬凑；若今天无单一主线，诚实把 `has_clear_conclusion` 设为 `false`。
6. **清晰标注信源性质**：未官宣的人事分析或传闻，必须将 `fact_type` 标为 `外媒分析/传闻`，与 `官方实锤` 严格区分。
""".strip()

PATROL_REPORT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "politics_econ_items": {
            "type": "array",
            "description": "【板块一：政经、高层论述与人事动态】≥65分入围（跳过近3天已推且无新进展的旧闻；有新进展标[续进]）。",
            "items": {
                "type": "object",
                "properties": {
                    "score": {"type": "integer", "description": "65-100；S级必须≥88且全篇总数≤3"},
                    "grade": {"type": "string", "description": "S级 / A级 / B+级"},
                    "score_basis": {"type": "string", "description": "极简得分依据（12-22字，如“最高层论述·新闻联播头条”或“跨3源·罕见副总理兼任”）"},
                    "source_label": {"type": "string"},
                    "fact_type": {"type": "string", "description": "官方实锤 | 硬数据/事件 | 外媒分析/传闻 | 全网热榜"},
                    "polarity": {"type": "string", "description": "正向/改善 | 中性/延续 | 承压/风险 | 争议/突发"},
                    "scope": {"type": "string", "description": "全国/宏观 | 国际/华人 | 行业/区域 | 局部个案"},
                    "title": {"type": "string", "description": "一事一题，若是昨日事件的新进展以 [续进] 开头"},
                    "facts": {"type": "string", "description": "仅写候选池确切提供的客观事实（1句话，30-75字，严禁脑补未出现的人名和数字）"},
                    "note": {"type": "string", "description": "可选短评（≤55字）：只写背景/温差/博弈/边界提示；若事实已自明，必须留空字符串 \"\"，绝不凑废话"},
                    "source_id": {"type": "integer", "description": "对应候选池编号 [N] 中的整数 N（程序自动映射原始链接）"},
                },
                "required": ["score", "grade", "score_basis", "source_label", "fact_type", "polarity", "scope", "title", "facts", "note", "source_id"],
            },
        },
        "global_chinese_items": {
            "type": "array",
            "description": "【板块二：国际博弈与全球华人热点】≥65分入围，一事一条，绝不拼凑无关事件。",
            "items": {
                "type": "object",
                "properties": {
                    "score": {"type": "integer"},
                    "grade": {"type": "string"},
                    "score_basis": {"type": "string"},
                    "source_label": {"type": "string"},
                    "fact_type": {"type": "string"},
                    "polarity": {"type": "string"},
                    "scope": {"type": "string"},
                    "title": {"type": "string"},
                    "facts": {"type": "string"},
                    "note": {"type": "string"},
                    "source_id": {"type": "integer"},
                },
                "required": ["score", "grade", "score_basis", "source_label", "fact_type", "polarity", "scope", "title", "facts", "note", "source_id"],
            },
        },
        "social_hot_items": {
            "type": "array",
            "description": "【板块三：全网社媒热榜精选（微博/知乎/抖音/头条/百度/澎湃）】≥65分入围，一事一条，尽量覆盖多平台。",
            "items": {
                "type": "object",
                "properties": {
                    "score": {"type": "integer"},
                    "grade": {"type": "string"},
                    "score_basis": {"type": "string"},
                    "source_label": {"type": "string"},
                    "fact_type": {"type": "string"},
                    "polarity": {"type": "string"},
                    "scope": {"type": "string"},
                    "title": {"type": "string"},
                    "facts": {"type": "string"},
                    "note": {"type": "string"},
                    "source_id": {"type": "integer"},
                },
                "required": ["score", "grade", "score_basis", "source_label", "fact_type", "polarity", "scope", "title", "facts", "note", "source_id"],
            },
        },
        "day_tier": {"type": "string", "description": "重磅日 | 常规日 | 平淡日"},
        "has_substantive_news": {"type": "boolean"},
        "has_clear_conclusion": {"type": "boolean", "description": "多条事实之间是否真有强关联主线？若为多点并行，诚实填 false。"},
        "honest_verdict": {"type": "string", "description": "1—2句实话定性（35-80字）。"},
        "synthesis_sections": {
            "type": "array",
            "description": "【最后生成】仅 1—2 条极简短的真实关联观察（总字数 ≤320字）；没强关联的孤立热点绝不硬凑！",
            "items": {
                "type": "object",
                "properties": {
                    "heading": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["heading", "body"],
            },
        },
        "headline": {"type": "string", "description": "平实客观主标题（≤28字）"},
        "skipped_history_note": {"type": "string", "description": "一句话说明今天跳过了哪些近3天已推过的无新进展旧闻（若无则写“无”）。"},
        "filtered_out_note": {"type": "string", "description": "一句话说明今天筛除了哪些 <65 分的噪音。"},
    },
    "required": [
        "politics_econ_items",
        "global_chinese_items",
        "social_hot_items",
        "day_tier",
        "has_substantive_news",
        "has_clear_conclusion",
        "honest_verdict",
        "synthesis_sections",
        "headline",
        "skipped_history_note",
        "filtered_out_note",
    ],
}


@dataclass
class NewsCandidate:
    track: str
    title: str
    source: str
    published_at: Optional[datetime]
    url: str
    snippet: str = ""
    hot_meta: str = ""
    official_direct: bool = False
    cross_sources: List[str] = field(default_factory=list)

    @property
    def priority_score(self) -> int:
        score = 18 if self.official_direct else 0
        # 跨源共振硬加分：同一事件多平台同时出现权重飙升
        if len(self.cross_sources) >= 2:
            score += min(len(self.cross_sources) * 7, 28)
        combined = f"{self.source} {self.title}"
        if self.track == "国际华人":
            for kw in AUTHORITATIVE_OVERSEAS:
                if kw.lower() in combined.lower():
                    score += 12
                    break
            if any(k in self.title for k in ("华人", "华裔", "華人", "華裔", "厨师", "廚師", "特朗普", "川普", "遇害", "遇袭", "遇襲", "欧盟", "关税", "顺差", "中欧", "中美", "日本")):
                score += 14
        elif self.track == "社媒热榜":
            if any(p in self.source for p in ("微博", "知乎", "抖音", "澎湃")):
                score += 10
            if any(k in self.title for k in ("死刑", "巨贪", "泄题", "招聘", "供暖", "银行", "存单", "字节", "裁员", "就业", "房价", "消费", "国补", "文艺", "经济", "华人", "厨师", "日本", "美国", "航展", "石油", "AI", "社保", "养老", "不良资产", "考研", "研究生")):
                score += 14
            if any(k in self.title for k in ("拜仁", "马刺", "灰熊", "NBA", "WTT", "欧冠", "英超", "穿搭", "甜品", "演唱会", "综艺", "男足", "KPL")):
                score -= 22
        else:
            if any(k in self.source for k in ("联合早报", "BBC", "纽约时报", "紐約時報", "人民日报", "新闻联播", "求是")):
                score += 14
            if any(k in self.title for k in ("政治局", "经济工作", "党外人士", "二十一大", "张国清", "張國清", "胡海峰", "陈吉宁", "陳吉寧", "上海", "职务调整", "文艺", "文藝", "求是", "评论员", "消费税", "涉企收费", "价格战", "地方保护", "华发", "地方债", "PPI", "CPI", "顺差", "以旧换新", "电力")):
                score += 14
        return score


@dataclass
class PanoramaItem:
    score: int
    grade: str
    score_basis: str
    source_label: str
    fact_type: str
    polarity: str
    scope: str
    title: str
    facts: str
    note: str
    source_url: str = ""


@dataclass
class SynthesisSection:
    heading: str
    body: str


@dataclass
class PatrolReport:
    politics_econ_items: List[PanoramaItem]
    global_chinese_items: List[PanoramaItem]
    social_hot_items: List[PanoramaItem]
    day_tier: str
    has_substantive_news: bool
    has_clear_conclusion: bool
    honest_verdict: str
    synthesis_sections: List[SynthesisSection]
    headline: str
    skipped_history_note: str
    filtered_out_note: str

    @classmethod
    def from_dict(cls, data: Dict[str, Any], id_to_url: Optional[Dict[int, str]] = None) -> "PatrolReport":
        id_map = id_to_url or {}

        def _int(v: Any, default: int = 70) -> int:
            try:
                return int(v)
            except Exception:
                return default

        def _parse_list(key: str) -> List[PanoramaItem]:
            out: List[PanoramaItem] = []
            for x in (data.get(key) or []):
                if not isinstance(x, dict):
                    continue
                sc = _int(x.get("score", 0))
                if sc < 65:
                    continue
                grade = "S级" if sc >= 88 else ("A级" if sc >= 74 else "B+级")
                sid = _int(x.get("source_id", 0), 0)
                url = id_map.get(sid, "") or str(x.get("source_url", "")).strip()
                out.append(
                    PanoramaItem(
                        score=sc,
                        grade=grade,
                        score_basis=str(x.get("score_basis", "")).strip(),
                        source_label=str(x.get("source_label", "")).strip(),
                        fact_type=str(x.get("fact_type", "硬数据/事件")).strip(),
                        polarity=str(x.get("polarity", "中性/延续")).strip(),
                        scope=str(x.get("scope", "局部个案")).strip(),
                        title=str(x.get("title", "")).strip(),
                        facts=str(x.get("facts", "")).strip(),
                        note=str(x.get("note", "")).strip(),
                        source_url=url,
                    )
                )
            out.sort(key=lambda item: item.score, reverse=True)
            return out

        pe = _parse_list("politics_econ_items")
        gc = _parse_list("global_chinese_items")
        sh = _parse_list("social_hot_items")

        # 硬约束 S 级稀缺上限：全篇最多保留得分最高的 3 条 S 级，超出者自动降为 A 级（87分封顶）
        all_s = [it for it in (pe + gc + sh) if it.grade == "S级"]
        if len(all_s) > 3:
            all_s.sort(key=lambda it: it.score, reverse=True)
            for demote in all_s[3:]:
                demote.grade = "A级"
                demote.score = min(demote.score, 87)

        secs = [
            SynthesisSection(heading=str(x.get("heading", "")).strip(), body=str(x.get("body", "")).strip())
            for x in (data.get("synthesis_sections") or [])
            if isinstance(x, dict) and str(x.get("body", "")).strip()
        ]
        has_any = bool(pe or gc or sh)
        return cls(
            politics_econ_items=pe,
            global_chinese_items=gc,
            social_hot_items=sh,
            day_tier=str(data.get("day_tier", "常规日" if has_any else "平淡日")).strip(),
            has_substantive_news=bool(data.get("has_substantive_news", has_any)) and has_any,
            has_clear_conclusion=bool(data.get("has_clear_conclusion", False)),
            honest_verdict=str(data.get("honest_verdict", "")).strip(),
            synthesis_sections=secs,
            headline=str(data.get("headline", "")).strip(),
            skipped_history_note=str(data.get("skipped_history_note", "无")).strip(),
            filtered_out_note=str(data.get("filtered_out_note", "")).strip(),
        )


def now_bjt() -> datetime:
    return datetime.now(BJT)


def resolve_mode(requested_mode: str, today: datetime) -> str:
    mode = (requested_mode or "auto").strip().lower()
    if mode != "auto":
        return mode
    return REVIEW_DATES.get((today.month, today.day), "daily")


def _clean_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    text = text.replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip()


def _http_get_with_retry(url: str, timeout: int = 15, retries: int = 2) -> requests.Response:
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=timeout)
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


# ===========================================================================
# 0、近 3 天历史已推清单加载（解决跨日重复推送！）
# ===========================================================================

def load_recent_pushed_history(today: datetime, lookback_days: int = 3) -> str:
    """从《经济会议台账.md》提取近 3 个历史日期（严格早于今天）的已推事件标题。"""
    if not LEDGER_PATH.exists():
        return "（尚无历史推送记录。）"
    content = LEDGER_PATH.read_text(encoding="utf-8")
    today_str = today.strftime("%Y-%m-%d")
    cutoff_str = (today - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    sections = re.split(r"(?m)(?=^## \d{4}-\d{2}-\d{2})", content)
    history_lines: List[str] = []
    for sec in sections:
        m = re.match(r"^## (\d{4}-\d{2}-\d{2})[^\n]*", sec)
        if not m:
            continue
        d = m.group(1)
        if d >= today_str or d < cutoff_str:
            continue
        # 提取该日所有粗体条目标题或事件名
        titles = re.findall(r"(?m)^\*\*\d+\.\s*(?:\[[^\]]+\]\s*)*(.+?)\*\*", sec)
        events = re.findall(r"(?m)^-\s*\*\*事件\*\*：(.+)$", sec)
        day_items = [re.sub(r"\s*\[原文\]\([^)]+\)", "", t).strip() for t in (titles + events)]
        if day_items:
            history_lines.append(f"- {d} 已推送：")
            for item in day_items[:18]:
                history_lines.append(f"  * {item}")
    return "\n".join(history_lines) if history_lines else "（近 3 天无历史推送记录。）"


# ===========================================================================
# 一、多源直抓模块（官媒 + 早报4频道 + 6大社媒热榜 + 港台/海外华人/外媒RSS）
# ===========================================================================

def fetch_xinwen_lianbo(today: datetime) -> List[NewsCandidate]:
    results: List[NewsCandidate] = []
    for delta in (0, 1):
        dt = today - timedelta(days=delta)
        dstr = dt.strftime("%Y%m%d")
        url = f"https://tv.cctv.com/lm/xwlb/day/{dstr}.shtml"
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=10)
            if resp.status_code != 200:
                continue
            resp.encoding = "utf-8"
            pairs = re.findall(
                r'<a[^>]+href="(https?://tv\.cctv\.com/[^"]+)"[^>]+title="([^"]{6,120})"',
                resp.text,
            )
            seen: set[str] = set()
            for href, raw_t in pairs:
                title = _clean_html(raw_t).replace("[视频]", "").strip()
                if not title or title in seen or title.startswith("《新闻联播》") or "二十四节气" in title:
                    continue
                seen.add(title)
                results.append(
                    NewsCandidate(
                        track="政经人事",
                        title=title,
                        source=f"新闻联播({dt.strftime('%m-%d')})",
                        published_at=dt.replace(hour=19, minute=0, second=0, microsecond=0),
                        url=href,
                        official_direct=True,
                    )
                )
            if results:
                break
        except Exception as exc:
            print(f"[抓取警告] 新闻联播({dstr}) 失败: {exc}", file=sys.stderr)
    return results


def fetch_peoples_daily(today: datetime) -> List[NewsCandidate]:
    results: List[NewsCandidate] = []
    sections = [
        ("node_01.html", "人民日报·头版"),
        ("node_02.html", "人民日报·要闻"),
        ("node_05.html", "人民日报·评论"),
    ]
    for delta in (0, 1):
        dt = today - timedelta(days=delta)
        dpath = dt.strftime("%Y%m/%d")
        for node, label in sections:
            url = f"http://paper.people.com.cn/rmrb/pc/layout/{dpath}/{node}"
            try:
                resp = requests.get(url, headers=HTTP_HEADERS, timeout=10)
                if resp.status_code != 200:
                    continue
                resp.encoding = "utf-8"
                matches = re.findall(
                    r'<a[^>]+href="([^"]*content_[^"]+)"[^>]*>([^<]{4,100})</a>',
                    resp.text,
                )
                for href, raw_t in matches:
                    title = _clean_html(raw_t)
                    if not title or title == "图片报道":
                        continue
                    results.append(
                        NewsCandidate(
                            track="政经人事",
                            title=title,
                            source=f"{label}({dt.strftime('%m-%d')})",
                            published_at=dt.replace(hour=7, minute=0, second=0, microsecond=0),
                            url=urllib.parse.urljoin(url, href),
                            official_direct=True,
                        )
                    )
            except Exception as exc:
                print(f"[抓取警告] 人民日报({dpath}/{node}) 失败: {exc}", file=sys.stderr)
    return results


def fetch_gov_cn_official(today: datetime) -> List[NewsCandidate]:
    results: List[NewsCandidate] = []
    policy_cutoff = (today - timedelta(days=7)).date()
    try:
        resp = _http_get_with_retry("https://www.gov.cn/zhengce/zuixin/ZUIXINZHENGCE.json", timeout=12, retries=1)
        resp.encoding = "utf-8"
        items = resp.json()
        if isinstance(items, list):
            for it in items[:15]:
                title = _clean_html(str(it.get("TITLE", "")))
                url = str(it.get("URL", "")).strip()
                pub_str = str(it.get("DOCRELPUBTIME", "")).strip()[:10]
                if not title or not url:
                    continue
                dt: Optional[datetime] = None
                if pub_str:
                    try:
                        dt = datetime.strptime(pub_str, "%Y-%m-%d").replace(tzinfo=BJT)
                        if dt.date() < policy_cutoff:
                            continue
                    except ValueError:
                        pass
                results.append(
                    NewsCandidate(
                        track="政经人事",
                        title=title,
                        source="中国政府网·政策",
                        published_at=dt,
                        url=url,
                        official_direct=True,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 中国政府网政策JSON失败: {exc}", file=sys.stderr)
    return results


def fetch_wscn_lives(today: datetime) -> List[NewsCandidate]:
    results: List[NewsCandidate] = []
    try:
        resp = _http_get_with_retry(
            "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&limit=30",
            timeout=10,
            retries=1,
        )
        for it in resp.json().get("data", {}).get("items", []):
            txt = _clean_html(str(it.get("content_text") or ""))
            title = _clean_html(str(it.get("title") or "")) or txt[:65]
            uri = str(it.get("uri") or "https://wallstreetcn.com/live/global")
            ts = it.get("display_time")
            dt = datetime.fromtimestamp(ts, tz=BJT) if isinstance(ts, (int, float)) else today
            if title and any(k in (title + txt) for k in ("中国", "央行", "财政", "发改委", "统计局", "海关", "商务部", "香港", "人民币", "A股", "楼市", "出口", "顺差", "关税", "欧盟", "中美", "CPI", "PPI", "GDP", "科技", "AI")):
                results.append(
                    NewsCandidate(
                        track="政经人事",
                        title=title,
                        source="华尔街见闻",
                        published_at=dt,
                        url=uri,
                        snippet=txt[:180] if txt != title else "",
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 华尔街见闻失败: {exc}", file=sys.stderr)
    return results


def fetch_zaobao_all(today: datetime) -> List[NewsCandidate]:
    results: List[NewsCandidate] = []
    pages = [
        ("https://www.zaobao.com/realtime/china", "联合早报·即时中国", "政经人事"),
        ("https://www.zaobao.com/news/china", "联合早报·中国", "政经人事"),
        ("https://www.zaobao.com/finance/china", "联合早报·中国财经", "政经人事"),
        ("https://www.zaobao.com/forum/views", "联合早报·言论", "国际华人"),
    ]
    cutoff = (today - timedelta(days=3)).date()
    seen_urls: set[str] = set()
    for page_url, label, default_track in pages:
        try:
            resp = _http_get_with_retry(page_url, timeout=15, retries=1)
            resp.encoding = "utf-8"
            pairs = re.findall(
                r'href="(/(?:realtime|news|finance|forum)/(?:china|views)/story(\d{8})-\d+)"[^>]*>(?:<[^>]+>)*([^<]{6,100})',
                resp.text,
            )
            for href, ymd, raw_t in pairs:
                full_url = "https://www.zaobao.com" + href
                if full_url in seen_urls:
                    continue
                title = _clean_html(raw_t)
                if len(title) < 6:
                    continue
                try:
                    dt = datetime.strptime(ymd, "%Y%m%d").replace(tzinfo=BJT)
                    if dt.date() < cutoff:
                        continue
                except ValueError:
                    dt = today
                seen_urls.add(full_url)
                track = (
                    "国际华人"
                    if any(k in title for k in ("美", "欧", "日", "澳", "俄", "印", "台", "华裔", "华人", "特朗普", "贸易", "情报", "移民"))
                    else default_track
                )
                results.append(
                    NewsCandidate(
                        track=track,
                        title=title,
                        source=label,
                        published_at=dt,
                        url=full_url,
                        official_direct=True,
                    )
                )
        except Exception as exc:
            print(f"[抓取警告] {label} 直抓失败: {exc}", file=sys.stderr)
    return results


def fetch_social_hotlists(today: datetime) -> List[NewsCandidate]:
    results: List[NewsCandidate] = []

    try:
        rw = _http_get_with_retry("https://60s.viki.moe/v2/weibo", timeout=12, retries=1).json()
        for rank, x in enumerate((rw.get("data") or [])[:35], 1):
            title = _clean_html(str(x.get("title") or ""))
            hv = x.get("hot_value")
            url = str(x.get("link") or f"https://s.weibo.com/weibo?q={urllib.parse.quote(title)}")
            hot_str = f"微博第{rank}·{int(hv)//10000}万" if isinstance(hv, (int, float)) and hv >= 10000 else f"微博第{rank}"
            if title:
                results.append(
                    NewsCandidate(
                        track="社媒热榜",
                        title=title,
                        source="微博热搜",
                        published_at=today,
                        url=url,
                        hot_meta=hot_str,
                        official_direct=True,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 微博热搜失败: {exc}", file=sys.stderr)

    time.sleep(1.5)

    try:
        rz = _http_get_with_retry("https://60s.viki.moe/v2/zhihu", timeout=12, retries=1).json()
        for rank, x in enumerate((rz.get("data") or [])[:30], 1):
            title = _clean_html(str(x.get("title") or ""))
            detail = _clean_html(str(x.get("detail") or ""))
            url = str(x.get("link") or "https://www.zhihu.com/hot")
            hv_desc = str(x.get("hot_value_desc") or f"知乎第{rank}")
            if title:
                results.append(
                    NewsCandidate(
                        track="社媒热榜",
                        title=title,
                        source="知乎热榜",
                        published_at=today,
                        url=url,
                        snippet=detail[:180],
                        hot_meta=f"知乎第{rank}·{hv_desc}",
                        official_direct=True,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 知乎热榜失败: {exc}", file=sys.stderr)

    try:
        rd = _http_get_with_retry("https://aweme.snssdk.com/aweme/v1/hot/search/list/", timeout=12, retries=1).json()
        for rank, x in enumerate((rd.get("data", {}).get("word_list") or [])[:35], 1):
            word = _clean_html(str(x.get("word") or ""))
            hv = x.get("hot_value")
            hot_str = f"抖音第{rank}·{int(hv)//10000}万" if isinstance(hv, (int, float)) and hv >= 10000 else f"抖音第{rank}"
            if word:
                results.append(
                    NewsCandidate(
                        track="社媒热榜",
                        title=word,
                        source="抖音热榜",
                        published_at=today,
                        url=f"https://www.douyin.com/search/{urllib.parse.quote(word)}",
                        hot_meta=hot_str,
                        official_direct=True,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 抖音官方热榜失败: {exc}", file=sys.stderr)

    try:
        rb = _http_get_with_retry("https://top.baidu.com/api/board?platform=wise&tab=realtime", timeout=10, retries=1).json()
        for rank, x in enumerate(rb["data"]["cards"][0]["content"][0]["content"][:30], 1):
            word = _clean_html(str(x.get("word") or ""))
            desc = _clean_html(str(x.get("desc") or ""))
            url = str(x.get("url") or f"https://www.baidu.com/s?wd={urllib.parse.quote(word)}")
            if word:
                results.append(
                    NewsCandidate(
                        track="社媒热榜",
                        title=word,
                        source="百度热搜",
                        published_at=today,
                        url=url,
                        snippet=desc[:160],
                        hot_meta=f"百度第{rank}",
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 百度热搜失败: {exc}", file=sys.stderr)

    try:
        rt = _http_get_with_retry("https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc", timeout=10, retries=1).json()
        for rank, x in enumerate((rt.get("data") or [])[:30], 1):
            title = _clean_html(str(x.get("Title") or ""))
            hot_val = x.get("HotValue")
            cid = str(x.get("ClusterIdStr") or x.get("ClusterId") or "").strip()
            raw_url = str(x.get("Url") or "")
            url = f"https://www.toutiao.com/trending/{cid}/" if cid else raw_url.split("?", 1)[0]
            hot_str = f"头条第{rank}·{int(hot_val)//10000}万" if hot_val and str(hot_val).isdigit() else f"头条第{rank}"
            if title and url:
                results.append(
                    NewsCandidate(
                        track="社媒热榜",
                        title=title,
                        source="头条热榜",
                        published_at=today,
                        url=url,
                        hot_meta=hot_str,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 头条热榜失败: {exc}", file=sys.stderr)

    try:
        rp = _http_get_with_retry("https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar", timeout=10, retries=1).json()
        for rank, x in enumerate((rp.get("data", {}).get("hotNews") or [])[:20], 1):
            title = _clean_html(str(x.get("name") or ""))
            cid = str(x.get("contId") or "")
            url = f"https://www.thepaper.cn/newsDetail_forward_{cid}" if cid else "https://www.thepaper.cn/"
            if title:
                results.append(
                    NewsCandidate(
                        track="社媒热榜",
                        title=title,
                        source="澎湃热榜",
                        published_at=today,
                        url=url,
                        hot_meta=f"澎湃第{rank}",
                        official_direct=True,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 澎湃热榜失败: {exc}", file=sys.stderr)

    return results


def _rss_specs(mode: str) -> List[tuple[str, str, str, str, str, int, bool]]:
    base_social_overseas = [
        ("政经人事", "北京 OR 上海 OR 政治局 OR 人事 OR 市委书记 OR 中共 OR 习近平 when:3d", "zh-Hant", "HK", "HK:zh-Hant", 72, True),
        ("国际华人", "华人 OR 华裔 OR 遇害 OR 遇袭 OR 侨联 特朗普 OR 美国 OR 日本 OR 纽约 when:3d", "zh-CN", "CN", "CN:zh-Hans", 72, True),
        ("国际华人", "華人 OR 華裔 OR 特朗普 OR 川普 遇害 OR 遇襲 OR 中美 OR 中歐 when:3d", "zh-Hant", "HK", "HK:zh-Hant", 72, True),
        ("国际华人", "(China OR Beijing) (economy OR Politburo OR Xi OR stimulus OR tariff OR trade OR exports OR deflation OR property OR tech OR EU OR Trump) when:2d", "en-US", "US", "US:en", 48, False),
        ("社媒热榜", "小红书 热议 OR 爆火 OR 刷屏 OR 争议 when:2d", "zh-CN", "CN", "CN:zh-Hans", 48, False),
    ]
    if mode == "review_cewc":
        return [
            ("政经人事", "中央经济工作会议 公报 全文 when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, True),
            ("政经人事", "site:qstheory.cn when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, True),
        ] + base_social_overseas
    if mode == "review_npc_report":
        return [
            ("政经人事", "政府工作报告 全文 GDP 预期目标 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, True),
            ("政经人事", "site:qstheory.cn when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, True),
        ] + base_social_overseas
    if mode == "review_budget":
        return [
            ("政经人事", "中央和地方预算草案 报告 支出 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, True),
        ] + base_social_overseas
    return [
        ("政经人事", "site:qstheory.cn 经济 OR 消费 OR 内需 OR 改革 OR 文艺 OR 治理 OR 调研 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, True),
        ("政经人事", "中央政治局会议 OR 国务院常务会议 OR 中央经济工作会议 OR 国家发改委 OR 财政部 OR 央行 when:2d", "zh-CN", "CN", "CN:zh-Hans", 48, False),
    ] + base_social_overseas


def fetch_google_news_rss(
    track: str,
    query: str,
    hl: str,
    gl: str,
    ceid: str,
    max_age_hours: int,
    today: datetime,
    official_direct: bool = False,
) -> List[NewsCandidate]:
    url = (
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote(query)
        + f"&hl={hl}&gl={gl}&ceid={ceid}"
    )
    results: List[NewsCandidate] = []
    cutoff = today - timedelta(hours=max_age_hours)
    try:
        resp = _http_get_with_retry(url, timeout=15, retries=2)
        root = ET.fromstring(resp.content)
        for item in root.findall(".//item"):
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()
            source_el = item.find("source")
            source = (source_el.text or "").strip() if source_el is not None else ""
            desc = _clean_html(item.findtext("description") or "")

            if not source and " - " in raw_title:
                title_part, source_part = raw_title.rsplit(" - ", 1)
                title = title_part.strip()
                source = source_part.strip()
            else:
                title = raw_title
                if source and title.endswith(f" - {source}"):
                    title = title[: -(len(source) + 3)].strip()

            pub_dt: Optional[datetime] = None
            if pub_raw:
                try:
                    pub_dt = parsedate_to_datetime(pub_raw).astimezone(BJT)
                except Exception:
                    pub_dt = None

            if pub_dt is not None and pub_dt < cutoff:
                continue

            if title and link:
                results.append(
                    NewsCandidate(
                        track=track,
                        title=title,
                        source=source or "新闻源",
                        published_at=pub_dt,
                        url=link,
                        snippet=desc[:150] if desc and desc != raw_title else "",
                        official_direct=official_direct,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] [{track}] RSS ({query[:20]}...) 失败: {exc}", file=sys.stderr)
    return results


# ===========================================================================
# 二、硬计算「跨源共振度」 + 并发直抓高优正文导语（防脑补！）
# ===========================================================================

def _title_tokens(title: str) -> Set[str]:
    """提取中文 2-gram 与英文词作为轻量跨源匹配指纹（过滤极泛词）。"""
    stop = {"中国", "美国", "今日", "最新", "回应", "发布", "经济", "发展", "工作", "公司", "媒体", "消息", "新闻", "报道"}
    zh = re.findall(r"[\u4e00-\u9fff]{2,}", title)
    tokens: Set[str] = set()
    for seg in zh:
        for i in range(len(seg) - 1):
            bg = seg[i : i + 2]
            if bg not in stop:
                tokens.add(bg)
    for en in re.findall(r"[A-Za-z]{4,}", title.lower()):
        if en not in {"china", "chinese", "beijing", "news", "says", "after", "with", "from", "that", "this"}:
            tokens.add(en)
    return tokens


def annotate_cross_source_resonance(all_items: List[NewsCandidate]) -> None:
    """统计每条候选在多少个不同来源/平台同时被报道，标注客观跨源共振度。"""
    token_sets = [_title_tokens(c.title) for c in all_items]
    for i, c in enumerate(all_items):
        t_i = token_sets[i]
        if len(t_i) < 3:
            continue
        matched_sources: Set[str] = {c.source.split("(")[0].split("·")[0]}
        for j, other in enumerate(all_items):
            if i == j:
                continue
            src_j = other.source.split("(")[0].split("·")[0]
            if src_j in matched_sources:
                continue
            t_j = token_sets[j]
            if not t_j:
                continue
            overlap = len(t_i & t_j)
            ratio = overlap / min(len(t_i), len(t_j))
            if overlap >= 3 and ratio >= 0.35:
                matched_sources.add(src_j)
        if len(matched_sources) >= 2:
            c.cross_sources = sorted(matched_sources)[:6]


def _fetch_page_lead(url: str) -> str:
    """抓取官网/媒体的 meta description 或首段导语（≤240字），防止模型只看标题脑补。"""
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=5)
        if resp.status_code != 200:
            return ""
        resp.encoding = resp.apparent_encoding or "utf-8"
        text = resp.text[:40000]
        # 优先取 meta description / og:description
        for pat in (
            r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]+content=["\']([^"\']{20,300})["\']',
            r'<meta[^>]+content=["\']([^"\']{20,300})["\'][^>]+(?:name|property)=["\'](?:description|og:description)["\']',
        ):
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                desc = _clean_html(m.group(1))
                if len(desc) >= 20 and "联合早报" not in desc[:8]:
                    return desc[:220]
        # 次选正文首段 <p>
        paras = [
            _clean_html(p)
            for p in re.findall(r"<p[^>]*>(.*?)</p>", text, re.IGNORECASE | re.S)
        ]
        good = [p for p in paras if len(p) >= 30 and not any(x in p for x in ("版权", "备案", "ICP", "点击查看", "客户端"))]
        if good:
            return " ".join(good[:2])[:220]
    except Exception:
        return ""
    return ""


def enrich_top_snippets(buckets: Dict[str, List[NewsCandidate]], max_fetch: int = 18) -> int:
    """并发为可直连的高优新闻（人民日报/联合早报/澎湃/政府网）补充真实正文导语。"""
    allow_domains = ("paper.people.com.cn", "www.zaobao.com", "www.thepaper.cn", "www.gov.cn")
    targets: List[NewsCandidate] = []
    for track in ("政经人事", "国际华人", "社媒热榜"):
        for c in buckets.get(track, [])[:12]:
            if not c.snippet and any(d in c.url for d in allow_domains):
                targets.append(c)
            if len(targets) >= max_fetch:
                break
        if len(targets) >= max_fetch:
            break

    enriched = 0
    if not targets:
        return 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        future_map = {pool.submit(_fetch_page_lead, c.url): c for c in targets}
        for fut in as_completed(future_map):
            lead = fut.result()
            if lead:
                future_map[fut].snippet = lead
                enriched += 1
    return enriched


def collect_news_candidates(mode: str, today: datetime) -> tuple[Dict[str, List[NewsCandidate]], int]:
    buckets: Dict[str, List[NewsCandidate]] = {
        "政经人事": [],
        "国际华人": [],
        "社媒热榜": [],
    }

    buckets["政经人事"].extend(fetch_xinwen_lianbo(today))
    buckets["政经人事"].extend(fetch_peoples_daily(today))
    buckets["政经人事"].extend(fetch_gov_cn_official(today))
    buckets["政经人事"].extend(fetch_wscn_lives(today))

    for c in fetch_zaobao_all(today):
        buckets.setdefault(c.track, []).append(c)

    buckets["社媒热榜"].extend(fetch_social_hotlists(today))

    for track, q, hl, gl, ceid, max_age_hours, is_official in _rss_specs(mode):
        buckets.setdefault(track, []).extend(
            fetch_google_news_rss(track, q, hl, gl, ceid, max_age_hours, today, official_direct=is_official)
        )

    all_raw = buckets["政经人事"] + buckets["国际华人"] + buckets["社媒热榜"]
    raw_total = len(all_raw)

    # 先全局计算跨源共振度，再按含共振分的总优先级排序去重
    annotate_cross_source_resonance(all_raw)

    quotas = {"政经人事": 38, "国际华人": 32, "社媒热榜": 42}
    seen_global: set[str] = set()
    final_buckets: Dict[str, List[NewsCandidate]] = {}
    for track, items in buckets.items():
        items.sort(
            key=lambda x: (
                x.priority_score,
                x.published_at.timestamp() if x.published_at else 0.0,
            ),
            reverse=True,
        )
        deduped: List[NewsCandidate] = []
        for c in items:
            norm = re.sub(r"[\W_]+", "", c.title.lower())[:22]
            if not norm or norm in seen_global:
                continue
            seen_global.add(norm)
            deduped.append(c)
            if len(deduped) >= quotas.get(track, 45):
                break
        final_buckets[track] = deduped

    enriched = enrich_top_snippets(final_buckets, max_fetch=18)
    print(f"[导语增强] 已并发抓回 {enriched} 条官网/早报/澎湃真实正文导语")
    return final_buckets, raw_total


def format_candidates_for_prompt(buckets: Dict[str, List[NewsCandidate]]) -> tuple[str, Dict[int, str]]:
    """不把冗长跳转 URL 塞进大模型，只给编号 [N]，节省 ~50% token 且彻底杜绝 URL 幻觉。"""
    sections: List[str] = []
    id_to_url: Dict[int, str] = {}
    idx = 1
    for track in ("政经人事", "国际华人", "社媒热榜"):
        items = buckets.get(track) or []
        if not items:
            continue
        lines = [f"### 【候选池：{track}】（共 {len(items)} 条）"]
        for c in items:
            id_to_url[idx] = c.url
            ts = c.published_at.strftime("%m-%d") if c.published_at else "近期"
            meta_parts: List[str] = []
            if c.hot_meta:
                meta_parts.append(c.hot_meta)
            if len(c.cross_sources) >= 2:
                meta_parts.append(f"跨{len(c.cross_sources)}源:{'/'.join(c.cross_sources[:3])}")
            meta = f" | {' · '.join(meta_parts)}" if meta_parts else ""
            line = f"[{idx}] ({ts}|{c.source}{meta}) {c.title}"
            if c.snippet:
                line += f"\n    导语: {c.snippet[:160]}"
            lines.append(line)
            idx += 1
        sections.append("\n".join(lines))
    return "\n\n".join(sections), id_to_url


def build_prompt(
    mode: str,
    today: datetime,
    buckets: Dict[str, List[NewsCandidate]],
    recent_history: str,
) -> tuple[str, str, Dict[int, str]]:
    date_str = today.strftime("%Y-%m-%d")
    news_block, id_to_url = format_candidates_for_prompt(buckets)

    system_instruction = "\n\n".join([
        "你是用户的私人全网总编，每天帮用户省掉刷人民日报、新闻联播、求是、联合早报、BBC/NYT中文、微博、知乎、抖音、头条、百度和澎湃的时间。",
        "所有事实必须严格来自下方【多源候选池】，每条填写对应的候选编号 source_id（整数），严禁脑补候选池未提供的具体数字、金额或人名。",
        PANORAMA_SCOPE,
        SCORING_RUBRIC,
        HARD_CONSTRAINTS,
    ])

    mode_hint = (
        f"今天是 {date_str}（北京时间）。请先核对下方【近3天已推送历史清单】避开无新进展的旧闻，"
        "再严格按“先事实、后短评”顺序生成今日《全网全景日参》：\n"
        "- 三大板块充分覆盖 ≥65 分的新增量（信息丰富时政经人事 5—7 条、国际华人 4—6 条、社媒热榜 5—7 条），一事一条，严禁拼凑无关事件。\n"
        "- 全篇 S 级（≥88分）严格控制在 0—3 条以内，优先给带“跨多源”或一级重磅硬事件的条目。\n"
        "- 每条 `note` 有真干货才写，事实已自明直接留空 `\"\"`，彻底零废话。\n"
        "- 最后写 1—2 条极简短的真实关联观察（总字数 ≤320 字）；无强关联不硬凑。"
    )
    if mode != "daily":
        mode_hint = f"今天是 {date_str}，处于【{mode_label(mode)}】特殊节点。\n" + mode_hint

    user_prompt = (
        f"{mode_hint}\n\n"
        f"=== 近 3 天已推送历史清单（无实质新进展必须跳过，有新进展请标 [续进]） ===\n{recent_history}\n\n"
        f"=== 今日多源候选池 ===\n{news_block}"
    )
    return system_instruction, user_prompt, id_to_url


def parse_report_json(raw_text: str, id_to_url: Optional[Dict[int, str]] = None) -> PatrolReport:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("模型返回的 JSON 顶层不是对象。")
    return PatrolReport.from_dict(data, id_to_url=id_to_url)


def run_deepseek_analysis(
    system_instruction: str,
    user_prompt: str,
    id_to_url: Dict[int, str],
) -> tuple[PatrolReport, str]:
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    print(f"[AI] 正在调用 DeepSeek 模型：{model}")
    schema_hint = (
        "\n\n请严格输出合法的 JSON 对象（不要输出任何 Markdown 解释文字），字段顺序与定义必须完全符合以下 JSON Schema：\n"
        + json.dumps(PATROL_REPORT_SCHEMA, ensure_ascii=False)
    )
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system_instruction + schema_hint},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
        },
        timeout=120,
    )
    resp.raise_for_status()
    return parse_report_json(resp.json()["choices"][0]["message"]["content"], id_to_url=id_to_url), f"deepseek/{model}"


def build_model_chain() -> List[str]:
    custom = os.environ.get("GEMINI_MODEL", "").strip()
    if not custom:
        return list(DEFAULT_MODEL_CHAIN)
    chain = [custom]
    for fallback in DEFAULT_MODEL_CHAIN:
        if fallback not in chain:
            chain.append(fallback)
    return chain


def run_ai_analysis(
    mode: str,
    today: datetime,
    buckets: Dict[str, List[NewsCandidate]],
    recent_history: str,
) -> tuple[PatrolReport, str]:
    total_candidates = sum(len(v) for v in buckets.values())
    if total_candidates == 0 and mode == "daily":
        return PatrolReport(
            politics_econ_items=[], global_chinese_items=[], social_hot_items=[],
            day_tier="平淡日", has_substantive_news=False, has_clear_conclusion=False,
            honest_verdict="今日未抓取到达标信息。", synthesis_sections=[],
            headline=f"{today.strftime('%Y-%m-%d')} 今日无达标动态",
            skipped_history_note="无", filtered_out_note="无候选。",
        ), "none"

    system_instruction, user_prompt, id_to_url = build_prompt(mode, today, buckets, recent_history)

    if os.environ.get("DEEPSEEK_API_KEY", "").strip():
        try:
            return run_deepseek_analysis(system_instruction, user_prompt, id_to_url)
        except Exception as exc:
            print(f"[AI警告] DeepSeek 失败，回退至 Gemini 思考模型链：{exc}", file=sys.stderr)

    from google import genai

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("缺少 GEMINI_API_KEY（或 DEEPSEEK_API_KEY）。")

    client = genai.Client(
        api_key=api_key,
        http_options={"retry_options": {"attempts": 1}},
    )

    last_err: Optional[Exception] = None
    for model in build_model_chain():
        try:
            print(f"[AI] 正在调用全尺寸思考模型：{model}（精简候选 {total_candidates} 条，prompt={len(user_prompt)}字）")
            interaction = client.interactions.create(
                model=model,
                system_instruction=system_instruction,
                input=user_prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": PATROL_REPORT_SCHEMA,
                },
                store=False,
                timeout=140.0,
            )
            output_text = getattr(interaction, "output_text", None)
            if not output_text:
                raise RuntimeError(f"模型 {model} 未返回文本（status={getattr(interaction, 'status', 'unknown')}）")
            return parse_report_json(output_text, id_to_url=id_to_url), model
        except Exception as exc:
            last_err = exc
            print(f"[AI警告] 模型 {model} 失败，尝试下一个全尺寸模型：{exc}", file=sys.stderr)

    raise RuntimeError(f"所有全尺寸模型均调用失败，最后错误：{last_err}")


def mode_label(mode: str) -> str:
    return {
        "daily": "全网全景日参",
        "review_cewc": "节点复盘·中央经济工作会议",
        "review_npc_report": "节点复盘·两会政府工作报告",
        "review_budget": "节点复盘·两会预算报告",
    }.get(mode, mode)


def render_ledger_entry(
    report: PatrolReport,
    today: datetime,
    mode: str,
    model_used: str,
    funnel_stats: str,
) -> str:
    date_str = today.strftime("%Y-%m-%d")
    tag = mode_label(mode)
    header = f"## {date_str}（{tag}）"

    if not report.has_substantive_news and mode == "daily":
        return f"\n{header}\n- 今日平淡，无 ≥65 分新增动态。（{funnel_stats}）\n"

    c_tag = "存在明确关联主线" if report.has_clear_conclusion else "多点并行·不硬凑结论"
    lines = [
        f"\n{header}",
        f"**标题**：{report.headline}（{report.day_tier} · {c_tag}）",
        "",
        f"> **实话定性**：{report.honest_verdict}",
        "",
    ]

    if report.synthesis_sections:
        lines.append("### 🧭 简短交叉观察")
        for sec in report.synthesis_sections:
            lines.append(f"- **{sec.heading}**：{sec.body}")
        lines.append("")

    def _dump(title: str, items: List[PanoramaItem]) -> None:
        if not items:
            return
        lines.append(f"### {title}（{len(items)} 条）")
        for idx, it in enumerate(items, 1):
            link = f" [原文]({it.source_url})" if it.source_url else ""
            basis = f"（{it.score_basis}）" if it.score_basis else ""
            lines.append(
                f"**{idx}. [{it.grade}·{it.score}{basis}] [{it.source_label} · {it.fact_type}] [{it.polarity} | {it.scope}] {it.title}**{link}"
            )
            lines.append(f"- **事实**：{it.facts}")
            if it.note:
                lines.append(f"- **短评**：{it.note}")
            lines.append("")

    _dump("🏛️ 一、政经、高层论述与人事动态", report.politics_econ_items)
    _dump("🌏 二、国际博弈与全球华人热点", report.global_chinese_items)
    _dump("🔥 三、全网社媒热榜精选（微博/知乎/抖音/头条/百度/澎湃）", report.social_hot_items)

    lines.append(
        f"<sub>漏斗：{funnel_stats} | 跳过旧闻：{report.skipped_history_note} | 筛除：{report.filtered_out_note} | 模型：{model_used}</sub>\n"
    )
    return "\n".join(lines)


def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def _score_pill(grade: str, score: int) -> str:
    cls = "sc-s" if (score >= 88 or grade.startswith("S")) else ("sc-a" if score >= 74 else "sc-b")
    return f'<span class="pl {cls}">{_esc(grade)}·{score}</span>'


def _meta_pills(fact_type: str, polarity: str, scope: str, score_basis: str) -> str:
    ft_cls = "ft-rumor" if ("传闻" in fact_type or "分析" in fact_type) else "ft-ok"
    if "正向" in polarity or "改善" in polarity:
        p_cls = "p-pos"
    elif "承压" in polarity or "风险" in polarity:
        p_cls = "p-neg"
    elif "争议" in polarity or "突发" in polarity:
        p_cls = "p-mix"
    else:
        p_cls = "p-neu"
    basis_html = f'<span class="bs">· {_esc(score_basis)}</span>' if score_basis else ""
    return (
        f'<span class="tg {ft_cls}">{_esc(fact_type)}</span>'
        f'<span class="tg {p_cls}">{_esc(polarity)}</span>'
        f'<span class="tg p-scp">{_esc(scope)}</span>'
        f'{basis_html}'
    )


def _shorten_url_for_display(url: str) -> str:
    if len(url) > 220:
        return ""
    return url


def render_push_html(
    report: PatrolReport,
    today: datetime,
    mode: str,
    model_used: str,
    funnel_stats: str,
) -> tuple[str, str]:
    date_str = today.strftime("%Y-%m-%d")
    weekday_cn = "一二三四五六日"[today.weekday()]
    tag = mode_label(mode)
    title = report.headline or f"{date_str} {tag}"
    tier_cls = "t-s" if "重磅" in report.day_tier else "t-a"
    all_items = report.politics_econ_items + report.global_chinese_items + report.social_hot_items
    s_n = sum(1 for x in all_items if x.grade == "S级")
    a_n = sum(1 for x in all_items if x.grade == "A级")
    b_n = len(all_items) - s_n - a_n

    css = (
        "<style>"
        ".w{font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;color:#1f2937;line-height:1.62;font-size:13.6px;max-width:680px;margin:0 auto}"
        ".hd{background:linear-gradient(135deg,#0f172a,#1e293b);color:#fff;padding:14px 16px;border-radius:10px;margin-bottom:12px}"
        ".hm{font-size:11px;opacity:.88;margin-bottom:5px}"
        ".ht{font-size:16.8px;font-weight:700;line-height:1.38;margin-bottom:7px}"
        ".hv{font-size:12.8px;line-height:1.54;color:#cbd5e1;border-top:1px solid rgba(255,255,255,.18);padding-top:7px}"
        ".t-s{background:#dc2626;color:#fff;padding:1px 6px;border-radius:4px;font-weight:700;margin-right:5px}"
        ".t-a{background:#2563eb;color:#fff;padding:1px 6px;border-radius:4px;font-weight:700;margin-right:5px}"
        ".syn{background:#f8fafc;border:1px solid #cbd5e1;border-top:3px solid #0f172a;border-radius:8px;padding:11px 13px;margin-bottom:14px}"
        ".syn-n{border-top-color:#64748b}"
        ".st{font-size:14px;font-weight:700;color:#0f172a;margin-bottom:7px}"
        ".si{margin-bottom:6px;color:#334155}.si b{color:#1e3a5f}"
        ".sec{margin-bottom:14px}"
        ".shd{font-size:14px;font-weight:700;padding-bottom:4px;margin-bottom:8px;border-bottom:2px solid}"
        ".sp{color:#1d4e89;border-color:#1d4e89}.so{color:#0f766e;border-color:#0f766e}.ss{color:#c2410c;border-color:#c2410c}"
        ".c{border-radius:7px;padding:8px 11px;margin-bottom:7px;border:1px solid #e2e8f0;border-left:3.5px solid #1d4e89;background:#fff}"
        ".co{background:#f0fdfa;border-color:#ccfbf1;border-left-color:#0f766e}"
        ".cs{background:#fff7ed;border-color:#ffedd5;border-left-color:#c2410c}"
        ".ct{margin-bottom:3px;font-weight:700;color:#0f172a}"
        ".pl{display:inline-block;color:#fff;font-size:10.8px;font-weight:700;padding:1px 5px;border-radius:4px;margin-right:4px}"
        ".sc-s{background:#dc2626}.sc-a{background:#1e3a5f}.sc-b{background:#64748b}"
        ".sr{display:inline-block;background:#e2e8f0;color:#334155;font-size:10.8px;font-weight:600;padding:1px 5px;border-radius:4px;margin-right:4px}"
        ".tg{display:inline-block;font-size:10.2px;padding:0 5px;border-radius:3px;margin-right:4px}"
        ".ft-ok{background:#dbeafe;color:#1e40af}.ft-rumor{background:#fef08a;color:#854d0e}"
        ".p-pos{background:#dcfce7;color:#166534}.p-neg{background:#fee2e2;color:#991b1b}.p-mix{background:#ffedd5;color:#9a3412}.p-neu{background:#e2e8f0;color:#334155}"
        ".p-scp{background:#f1f5f9;color:#475569;border:1px solid #cbd5e1}"
        ".bs{font-size:10.5px;color:#64748b}"
        ".cf{font-size:12.9px;color:#334155;margin:4px 0 2px}.cn{font-size:12.5px;color:#475569}"
        ".ft{background:#f1f5f9;border-radius:7px;padding:9px 11px;font-size:11.2px;color:#475569;line-height:1.56}"
        "a{color:#1d4e89;text-decoration:none}"
        "</style>"
    )

    parts: List[str] = [
        css,
        '<div class="w"><div class="hd">',
        f'<div class="hm"><span class="{tier_cls}">{_esc(report.day_tier)}</span>{_esc(tag)} · {date_str} 周{weekday_cn} · S:{s_n} / A:{a_n} / B+:{b_n}</div>',
        f'<div class="ht">{_esc(title)}</div>',
        f'<div class="hv">{_esc(report.honest_verdict)}</div></div>',
    ]

    if report.synthesis_sections:
        syn_cls = "syn" if report.has_clear_conclusion else "syn syn-n"
        box_title = "🧭 简短交叉观察（有关联才关联）" if report.has_clear_conclusion else "🧭 今日多点梳理（不硬凑单一结论）"
        parts.append(f'<div class="{syn_cls}"><div class="st">{box_title}</div>')
        for sec in report.synthesis_sections:
            parts.append(f'<div class="si"><b>• {_esc(sec.heading)}：</b>{_esc(sec.body)}</div>')
        parts.append("</div>")

    def _render(heading: str, hd_cls: str, card_cls: str, items: List[PanoramaItem]) -> None:
        if not items:
            return
        parts.append(f'<div class="sec"><div class="shd {hd_cls}">{heading}（{len(items)}条）</div>')
        for it in items:
            safe_url = _shorten_url_for_display(it.source_url)
            link_html = f' · <a href="{_esc(safe_url)}">原文↗</a>' if safe_url else ""
            if it.note:
                body_html = (
                    f'<div class="cf"><b>事实：</b>{_esc(it.facts)}</div>'
                    f'<div class="cn"><b>短评：</b>{_esc(it.note)}{link_html}</div>'
                )
            else:
                body_html = f'<div class="cf">{_esc(it.facts)}{link_html}</div>'
            parts.append(
                f'<div class="c {card_cls}">'
                f'<div class="ct">{_score_pill(it.grade, it.score)}<span class="sr">{_esc(it.source_label)}</span>{_esc(it.title)}</div>'
                f'<div>{_meta_pills(it.fact_type, it.polarity, it.scope, it.score_basis)}</div>'
                f'{body_html}'
                '</div>'
            )
        parts.append("</div>")

    _render("🏛️ 一、政经、高层论述与人事动态", "sp", "", report.politics_econ_items)
    _render("🌏 二、国际博弈与全球华人热点", "so", "co", report.global_chinese_items)
    _render("🔥 三、全网社媒热榜（微博/知乎/抖音/头条/百度/澎湃）", "ss", "cs", report.social_hot_items)

    parts.append(
        '<div class="ft">'
        f'<b>📊 漏斗</b>：{_esc(funnel_stats)}<br/>'
        f'<b>♻️ 跨日去重</b>：{_esc(report.skipped_history_note)}<br/>'
        f'<b>🧹 筛除噪音</b>：{_esc(report.filtered_out_note)}<br/>'
        '<b>📏 分级尺</b>：S级≥88(稀缺≤3条) / A级74-87 / B+级65-73，结合跨源共振与官网导语防脑补<br/>'
        f'<b>🧠 模型</b>：{_esc(model_used)} · 完整链接已归档《经济会议台账.md》'
        '</div></div>'
    )
    html_out = "".join(parts)
    if len(html_out) > 19000:
        html_out = re.sub(r' · <a href="[^"]+">原文↗</a>', "", html_out)
    return title, html_out


def append_to_ledger(entry_md: str, today: datetime, mode: str, force: bool = False) -> bool:
    if not LEDGER_PATH.exists():
        LEDGER_PATH.write_text("# 中国政经与全网舆论巡检台账\n", encoding="utf-8")

    content = LEDGER_PATH.read_text(encoding="utf-8")
    date_header = f"## {today.strftime('%Y-%m-%d')}（{mode_label(mode)}）"

    if date_header in content and not force:
        print(f"[台账] 已存在条目“{date_header}”，跳过重复写入。")
        return False

    if date_header in content and force:
        idx = content.index(date_header)
        next_match = re.search(r"\n## \d{4}-\d{2}-\d{2}", content[idx + len(date_header):])
        if next_match:
            end_idx = idx + len(date_header) + next_match.start()
            content = content[:idx].rstrip() + "\n" + entry_md + content[end_idx:]
        else:
            content = content[:idx].rstrip() + "\n" + entry_md
        LEDGER_PATH.write_text(content, encoding="utf-8")
        print(f"[台账] 已覆盖更新 {LEDGER_PATH.name}：{date_header}")
        return True

    with LEDGER_PATH.open("a", encoding="utf-8") as f:
        if not content.endswith("\n"):
            f.write("\n")
        f.write(entry_md)
    print(f"[台账] 已追加写入 {LEDGER_PATH.name}：{date_header}")
    return True


def push_pushplus(token: str, title: str, content_html: str) -> None:
    resp = requests.post(
        "https://www.pushplus.plus/send",
        json={
            "token": token,
            "title": title[:100],
            "content": content_html,
            "template": "html",
        },
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 200:
        raise RuntimeError(f"PushPlus 推送失败: {data}")
    print(f"[推送] PushPlus HTML V6 发送成功（len={len(content_html)}, msg={data.get('msg')}）")


def push_serverchan(sendkey: str, title: str, content_md: str) -> None:
    resp = requests.post(
        f"https://sctapi.ftqq.com/{sendkey}.send",
        data={"title": title[:100], "desp": content_md},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"Server酱 推送失败: {data}")
    print("[推送] Server酱 发送成功")


def send_notifications(title: str, content_html: str, content_md: str) -> int:
    pushplus_token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    serverchan_key = os.environ.get("SERVERCHAN_SENDKEY", "").strip()
    sent = 0
    if pushplus_token:
        push_pushplus(pushplus_token, title, content_html)
        sent += 1
    if serverchan_key:
        push_serverchan(serverchan_key, title, content_md)
        sent += 1
    if sent == 0:
        print("[推送] 未配置推送 Token，内容预览：\n" + content_md)
    return sent


def parse_bool_env(name: str, default: bool = False) -> bool:
    val = os.environ.get(name, "").strip().lower()
    if not val:
        return default
    return val in {"1", "true", "yes", "on"}


def main() -> int:
    parser = argparse.ArgumentParser(description="中文世界全景日参 V6")
    parser.add_argument(
        "--mode",
        default=os.environ.get("PATROL_MODE", "auto"),
        choices=["auto", "daily", "review_cewc", "review_npc_report", "review_budget"],
    )
    parser.add_argument("--test-push", action="store_true")
    parser.add_argument("--always-push", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    today = now_bjt()
    mode = resolve_mode(args.mode, today)
    always_push = args.always_push or parse_bool_env("ALWAYS_PUSH", False)
    force_run = args.force or parse_bool_env("FORCE_RUN", False)

    print(f"[启动] 当前北京时间：{today.strftime('%Y-%m-%d %H:%M:%S')} | 模式：{mode}（{mode_label(mode)}）")

    if not force_run and LEDGER_PATH.exists():
        date_header = f"## {today.strftime('%Y-%m-%d')}（{mode_label(mode)}）"
        if date_header in LEDGER_PATH.read_text(encoding="utf-8"):
            print(f"[跳过] 台账已存在“{date_header}”，本次为兜底补跑触发，直接 0 消耗退出。")
            return 0

    recent_history = load_recent_pushed_history(today, lookback_days=3)
    buckets, raw_total = collect_news_candidates(mode, today)
    dedup_total = sum(len(v) for v in buckets.values())
    counts_str = " / ".join(f"{k}:{len(v)}" for k, v in buckets.items())
    print(f"[抓取] 原始 {raw_total} 条 -> 去重入池 {dedup_total} 条（{counts_str}）")

    report, model_used = run_ai_analysis(mode, today, buckets, recent_history)
    selected_total = (
        len(report.politics_econ_items)
        + len(report.global_chinese_items)
        + len(report.social_hot_items)
    )
    s_n = sum(1 for x in (report.politics_econ_items + report.global_chinese_items + report.social_hot_items) if x.grade == "S级")
    funnel_stats = (
        f"12路抓取 {raw_total} 条 → 去重评估 {dedup_total} 条 → ≥65分入选 {selected_total} 条（S级仅{s_n}条）"
    )
    print(
        f"[结果] model={model_used} | tier={report.day_tier} | clear_conclusion={report.has_clear_conclusion} | {funnel_stats}"
    )

    entry_md = render_ledger_entry(report, today, mode, model_used, funnel_stats)
    written = append_to_ledger(entry_md, today, mode, force=force_run)
    if not written and not force_run:
        return 0

    if report.has_substantive_news or mode != "daily" or always_push:
        title, html_body = render_push_html(report, today, mode, model_used, funnel_stats)
        send_notifications(title, html_body, entry_md)
    else:
        print("[推送] 今日平淡（无 ≥65 分新增动态），静默记台账不打扰。")

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"[错误] 运行失败：{exc}", file=sys.stderr)
        sys.exit(1)
