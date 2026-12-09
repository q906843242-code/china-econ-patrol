#!/usr/bin/env python3
"""
中国政经政策环境 × 社会舆论 × 外媒涉华 自动巡检与微信早报脚本

核心流程：
1. 免费多源直抓（0 搜索配额消耗）：
   - [官媒直抓·政经权威]
     * 央视网《新闻联播》最新完整目录（tv.cctv.com）
     * 《人民日报》官方电子版头版 + 要闻版 + 评论版（paper.people.com.cn）
     * 《求是》网最新刊发/深度调研/评论（qstheory.cn）
     * 中国政府网最新政策文件 JSON + 要闻页（gov.cn）
     * Google News 央媒/部委/宏观数据专项 RSS
   - [国内社会舆论] 民生、就业、消费、楼市、行业与重大科技/社会热议焦点（过滤娱乐八卦）
   - [外媒涉华观察] 路透/彭博/FT/WSJ/CNBC/SCMP/联合早报等海外主流媒体多视角涉华报道
2. 调用 Gemini API (google-genai Interactions API + 严格 JSON Schema) 系统整理：
   - 第一板块不硬限条数，充分拼出当前国内政策环境与趋势全景；
   - 第二、三板块按热门程度、重要性与特殊性综合推送多条并配深度分析；
   - 内置自动容灾降级链（gemini-4-hydrogen -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite）。
3. 追加写入仓库《经济会议台账.md》（同日自动去重），并推送移动端报刊级 HTML 早报到微信。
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
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

BJT = timezone(timedelta(hours=8))
REPO_ROOT = Path(__file__).resolve().parent.parent
LEDGER_PATH = REPO_ROOT / "经济会议台账.md"

DEFAULT_MODEL_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.1-flash-lite",
]

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    )
}

AUTHORITATIVE_DOMESTIC = (
    "新闻联播", "人民日报", "求是", "中国政府网", "新华社", "新华网", "人民网",
    "国务院", "央视", "经济日报", "中国新闻网", "中新网", "中国经济网",
    "证券时报", "上海证券报", "中国证券报", "第一财经", "财新", "21财经",
    "21世纪经济报道", "澎湃", "界面", "新京报", "南方周末", "经济参考报",
    "三联", "国家发改委", "财政部", "中国人民银行",
)

AUTHORITATIVE_OVERSEAS = (
    "Reuters", "Bloomberg", "Financial Times", "FT", "Wall Street Journal", "WSJ",
    "The Economist", "CNBC", "South China Morning Post", "SCMP", "Nikkei",
    "BBC", "New York Times", "Associated Press", "AP News", "CNN", "ABC News",
    "Guardian", "Forbes", "联合早报", "早报", "路透", "彭博", "金融时报",
    "华尔街日报", "日经", "BBC中文",
)

REVIEW_DATES = {
    (12, 20): "review_cewc",
    (3, 10): "review_npc_report",
    (3, 15): "review_budget",
}

BASELINE_CONTEXT = """
【长期分析基准与核对尺】
1. 核心主线：以中国式现代化为总纲，五条分线为“新质生产力/现代化产业体系、内需主导、改革攻坚、民生增收、安全与从严治党”；2027年下半年将召开党的二十一大，2026—2027年处于“交账期”。
2. 供需定性：《求是》2026年第18—21期系列文章将核心矛盾定性为“供强需弱、新强旧弱、外强内弱”，点破间接税财税体制与GDP考核对“重生产轻消费”的内生激励。
3. 历史规律：过去五年“花钱型/给钱型”政策基本落地，“动制度型/分钱型”改革长期滞后。
4. 2026年12月7日中央政治局会议最新定调：总基调从“提质增效”转向“以进促稳”；“就业优先战略”首次与“扩大内需战略”并列；再提“促进投资止跌回稳”；房地产转向“新模式基础制度平稳落地”；财政强调“更加积极有效”；“完善资本市场稳市机制”。
5. 五项“动真格”验真尺（12—18个月内动3条以上才算实质转折）：
   ① 消费税征收环节后移并稳步下划地方有无明确时间表
   ② “投资于人”（教育、医疗、养老、托育）财政支出增速是否超过基建
   ③ 城乡居民增收计划有无量化目标
   ④ 地方政绩考核是否实质纳入消费/居民收入类指标
   ⑤ 整治“内卷式”竞争有无针对地方违规补贴招商的实质问责或退出案例
""".strip()

PATROL_REPORT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "has_substantive_news": {
            "type": "boolean",
            "description": (
                "本次抓取中是否存在值得推送的实质性内容（权威政经会议/官媒重磅定调/政策文件/宏观数据，或重要社会舆论与外媒涉华动态）。"
                "仅在全天极度平淡、毫无实质信息时才设为 false。"
            ),
        },
        "headline": {
            "type": "string",
            "description": "微信早报主标题（28字以内，凝练概括今日最重要的政经主轴与热点）",
        },
        "tldr_bullets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "4—6 条“30秒速览”要点，覆盖主板块和辅板块核心内容，每条以 🏛️ / 🔥 / 🌍 开头",
        },
        "core_meetings": {
            "type": "array",
            "description": (
                "【核心主板块】基于《新闻联播》、《人民日报》（头版/要闻/评论）、《求是》、中国政府网最新文件、部委及宏观硬数据系统整理的国内政策环境全景。"
                "不设死板条数上限，按实际重要报道充分展开（通常 4—8 条），确保读者能够拼出完整的当前政策趋势、政治周期信号与国内政策环境，绝不能只给 1 条。"
            ),
            "items": {
                "type": "object",
                "properties": {
                    "channel": {
                        "type": "string",
                        "description": "权威信源标签（如“新闻联播”“人民日报头版”“人民日报评论”“求是调研”“求是文章”“中国政府网”“宏观数据”“部委动态”）",
                    },
                    "event": {"type": "string", "description": "会议、文章、人事变动、政策文件或宏观数据事件名"},
                    "core_content": {"type": "string", "description": "核心增量内容：新提法、新部署、重点调研发现、人事/周期信号或硬数据"},
                    "policy_signal": {"type": "string", "description": "政策趋势与含金量解读：区分“给钱型”与“动制度型”，说明它释放了什么政策环境信号"},
                    "indicator_hits": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "关联的五项验真尺或关键主线标签（如“①消费税”“②投资于人”“二十一大周期”“消费生态”），无则空数组",
                    },
                    "source_title": {"type": "string", "description": "原始权威标题（必须来自候选池）"},
                    "source_url": {"type": "string", "description": "直接复制候选池中的原始 URL，严禁编造"},
                },
                "required": ["channel", "event", "core_content", "policy_signal", "indicator_hits", "source_title", "source_url"],
            },
        },
        "domestic_hotspots": {
            "type": "array",
            "description": (
                "【辅板块1】国内社会热点与舆论焦点。按热门程度、重要性与特殊性综合筛选多条（通常 3—5 条，绝不只挑 1 条），"
                "涵盖民生消费体感、就业职场、行业动向、科技/重大社会事件等；坚决过滤娱乐八卦和明星绯闻。"
            ),
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "热点事件/舆论议题简短标题"},
                    "heat_tag": {"type": "string", "description": "入选标签（如“民生体感”“行业异动”“舆论热议”“重大突破”“特殊信号”）"},
                    "facts": {"type": "string", "description": "核心事实与社会关注/争议焦点"},
                    "analysis": {"type": "string", "description": "深度分析：背后折射了怎样的经济冷暖、收入预期、治理痛点或产业趋势"},
                    "source_title": {"type": "string", "description": "来源媒体及标题（必须来自候选池）"},
                    "source_url": {"type": "string", "description": "直接复制候选池中的原始 URL"},
                },
                "required": ["topic", "heat_tag", "facts", "analysis", "source_title", "source_url"],
            },
        },
        "overseas_views": {
            "type": "array",
            "description": (
                "【辅板块2】国外主流媒体涉华报道。按媒体分量、议题重要性与视角特殊性综合挑选多条（通常 3—5 条，绝不只挑 1 条），"
                "尽量涵盖不同媒体与议题维度（如外贸顺差、中美关税与贸易停战评估、华尔街机构展望、科技/供应链、亚太周边互动等）。"
            ),
            "items": {
                "type": "object",
                "properties": {
                    "outlet": {"type": "string", "description": "外媒名称（如 Reuters / CNBC / CNN / 联合早报 / FT / Bloomberg）"},
                    "topic": {"type": "string", "description": "用简洁中文概括该外媒报道主题"},
                    "key_points": {"type": "string", "description": "外媒重点报道的核心事实、数据或华尔街/智库观点"},
                    "analysis": {"type": "string", "description": "客观评析：外媒视角与国内官方口径有何“温差”？哪些值得警惕、哪些属于海外惯性叙事？"},
                    "source_url": {"type": "string", "description": "直接复制候选池中的原始 URL"},
                },
                "required": ["outlet", "topic", "key_points", "analysis", "source_url"],
            },
        },
        "macro_synthesis": {
            "type": "string",
            "description": (
                "全景综合研判（150—260字）：先把第一板块的多个官方信号拼成清晰的“当前国内政策环境与趋势画像”"
                "（经济定调、政治/人事周期、党报党刊舆论引导），再与第二板块民间体感、第三板块外媒外部视角交叉对照，"
                "给出有穿透力的阶段性结论。"
            ),
        },
    },
    "required": [
        "has_substantive_news",
        "headline",
        "tldr_bullets",
        "core_meetings",
        "domestic_hotspots",
        "overseas_views",
        "macro_synthesis",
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
    official_direct: bool = False

    @property
    def priority_score(self) -> int:
        score = 20 if self.official_direct else 0
        combined = f"{self.source} {self.title}"
        if self.track == "外媒涉华":
            for kw in AUTHORITATIVE_OVERSEAS:
                if kw.lower() in combined.lower():
                    score += 12
                    break
        else:
            for kw in AUTHORITATIVE_DOMESTIC:
                if kw in combined:
                    score += 10
                    break
        if any(
            k in self.title
            for k in (
                "政治局会议", "中央经济工作会议", "国务院常务会议", "国常会",
                "党外人士座谈会", "二十一大", "财经委员会", "深改委", "政府工作报告",
                "预算报告", "求是", "评论员", "消费税", "投资于人", "扩大内需",
                "促消费", "供强需弱", "就业优先", "人事", "职务调整", "贸易顺差",
                "CPI", "PPI", "社零", "胖东来", "超算", "人工智能",
                "trade surplus", "Politburo", "stimulus", "deflation", "tariff", "Goldman",
            )
        ):
            score += 8
        return score


@dataclass
class MeetingItem:
    channel: str
    event: str
    core_content: str
    policy_signal: str
    indicator_hits: List[str] = field(default_factory=list)
    source_title: str = ""
    source_url: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MeetingItem":
        return cls(
            channel=str(data.get("channel", "权威动态")).strip(),
            event=str(data.get("event", "")).strip(),
            core_content=str(data.get("core_content", "")).strip(),
            policy_signal=str(data.get("policy_signal", "")).strip(),
            indicator_hits=[str(x).strip() for x in (data.get("indicator_hits") or []) if str(x).strip()],
            source_title=str(data.get("source_title", "")).strip(),
            source_url=str(data.get("source_url", "")).strip(),
        )


@dataclass
class HotspotItem:
    topic: str
    heat_tag: str
    facts: str
    analysis: str
    source_title: str = ""
    source_url: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HotspotItem":
        return cls(
            topic=str(data.get("topic", "")).strip(),
            heat_tag=str(data.get("heat_tag", "舆论焦点")).strip(),
            facts=str(data.get("facts", "")).strip(),
            analysis=str(data.get("analysis", "")).strip(),
            source_title=str(data.get("source_title", "")).strip(),
            source_url=str(data.get("source_url", "")).strip(),
        )


@dataclass
class OverseasItem:
    outlet: str
    topic: str
    key_points: str
    analysis: str
    source_url: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OverseasItem":
        return cls(
            outlet=str(data.get("outlet", "")).strip(),
            topic=str(data.get("topic", "")).strip(),
            key_points=str(data.get("key_points", "")).strip(),
            analysis=str(data.get("analysis", "")).strip(),
            source_url=str(data.get("source_url", "")).strip(),
        )


@dataclass
class PatrolReport:
    has_substantive_news: bool
    headline: str
    tldr_bullets: List[str] = field(default_factory=list)
    core_meetings: List[MeetingItem] = field(default_factory=list)
    domestic_hotspots: List[HotspotItem] = field(default_factory=list)
    overseas_views: List[OverseasItem] = field(default_factory=list)
    macro_synthesis: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PatrolReport":
        return cls(
            has_substantive_news=bool(data.get("has_substantive_news", False)),
            headline=str(data.get("headline", "")).strip(),
            tldr_bullets=[str(x).strip() for x in (data.get("tldr_bullets") or []) if str(x).strip()],
            core_meetings=[MeetingItem.from_dict(x) for x in (data.get("core_meetings") or []) if isinstance(x, dict)],
            domestic_hotspots=[HotspotItem.from_dict(x) for x in (data.get("domestic_hotspots") or []) if isinstance(x, dict)],
            overseas_views=[OverseasItem.from_dict(x) for x in (data.get("overseas_views") or []) if isinstance(x, dict)],
            macro_synthesis=str(data.get("macro_synthesis", "")).strip(),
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


# ---------------------------------------------------------------------------
# 官媒官网直抓模块：新闻联播 + 人民日报 + 求是网 + 中国政府网
# ---------------------------------------------------------------------------

def fetch_xinwen_lianbo(today: datetime) -> List[NewsCandidate]:
    """直抓央视网《新闻联播》最新一期完整目录（优先今天，未播则取昨天）。"""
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
                if not title or title in seen:
                    continue
                if title.startswith("《新闻联播》") or "二十四节气" in title:
                    continue
                seen.add(title)
                results.append(
                    NewsCandidate(
                        track="政经权威",
                        title=title,
                        source=f"新闻联播({dt.strftime('%m-%d')})",
                        published_at=dt.replace(hour=19, minute=0, second=0, microsecond=0),
                        url=href,
                        official_direct=True,
                    )
                )
            if results:
                break  # 拿到最新一期完整联播即可
        except Exception as exc:
            print(f"[抓取警告] 新闻联播({dstr}) 抓取失败: {exc}", file=sys.stderr)
    return results


def fetch_peoples_daily(today: datetime) -> List[NewsCandidate]:
    """直抓《人民日报》官方电子版（当日+昨日的 01头版、02要闻、05评论版）。"""
    results: List[NewsCandidate] = []
    sections = [
        ("node_01.html", "人民日报·头版"),
        ("node_02.html", "人民日报·要闻"),
        ("node_05.html", "人民日报·评论"),
    ]
    for delta in (0, 1):
        dt = today - timedelta(days=delta)
        dpath = dt.strftime("%Y%m/%d")
        got_day = False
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
                    full_url = urllib.parse.urljoin(url, href)
                    results.append(
                        NewsCandidate(
                            track="政经权威",
                            title=title,
                            source=f"{label}({dt.strftime('%m-%d')})",
                            published_at=dt.replace(hour=7, minute=0, second=0, microsecond=0),
                            url=full_url,
                            official_direct=True,
                        )
                    )
                    got_day = True
            except Exception as exc:
                print(f"[抓取警告] 人民日报({dpath}/{node}) 抓取失败: {exc}", file=sys.stderr)
        if got_day and delta == 0 and len(results) >= 10:
            break  # 当日三版已齐全则足够，不混入过多昨日旧版
    return results


def fetch_gov_cn_official(max_age_hours: int, today: datetime) -> List[NewsCandidate]:
    """直抓中国政府网最新政策文件 JSON + 要闻页。"""
    results: List[NewsCandidate] = []
    # 政策文件按 7 天回看（红头文件发布频次低、含金量极高）
    policy_cutoff = (today - timedelta(days=7)).date()
    try:
        resp = _http_get_with_retry("https://www.gov.cn/zhengce/zuixin/ZUIXINZHENGCE.json", timeout=12, retries=1)
        resp.encoding = "utf-8"
        items = resp.json()
        if isinstance(items, list):
            for it in items[:25]:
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
                        track="政经权威",
                        title=title,
                        source="中国政府网·最新政策",
                        published_at=dt,
                        url=url,
                        official_direct=True,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 中国政府网政策JSON抓取失败: {exc}", file=sys.stderr)

    # 要闻页
    yaowen_url = "https://www.gov.cn/yaowen/liebiao/index.htm"
    cutoff_date = (today - timedelta(hours=max_age_hours)).date()
    try:
        resp = _http_get_with_retry(yaowen_url, timeout=12, retries=1)
        resp.encoding = "utf-8"
        pattern = re.compile(
            r'<a[^>]+href="([^"]+)"[^>]*>([^<]{6,120})</a>\s*</h4>\s*<span[^>]*>(\d{4}-\d{2}-\d{2})</span>',
            re.IGNORECASE,
        )
        for href, raw_title, date_str in pattern.findall(resp.text):
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=BJT)
            except ValueError:
                continue
            if dt.date() < cutoff_date:
                continue
            title = _clean_html(raw_title)
            if title:
                results.append(
                    NewsCandidate(
                        track="政经权威",
                        title=title,
                        source="中国政府网·要闻",
                        published_at=dt,
                        url=urllib.parse.urljoin(yaowen_url, href),
                        official_direct=True,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] 中国政府网要闻抓取失败: {exc}", file=sys.stderr)
    return results


def _rss_specs(mode: str) -> List[tuple[str, str, str, str, str, int, bool]]:
    """返回 [(track, query, hl, gl, ceid, max_age_hours, official_direct), ...]。"""
    if mode == "review_cewc":
        return [
            ("政经权威", "中央经济工作会议 公报 全文 when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, True),
            ("政经权威", "中央经济工作会议 扩大内需 OR 消费税 OR 投资于人 OR 居民增收 OR 内卷 when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, False),
            ("政经权威", "site:qstheory.cn when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, True),
            ("社会舆论", "中央经济工作会议 民生 OR 就业 OR 房价 OR 消费 热议 when:7d", "zh-CN", "CN", "CN:zh-Hans", 7 * 24, False),
            ("外媒涉华", "(China OR Beijing) (Central Economic Work Conference OR stimulus OR economy OR tariff) when:10d", "en-US", "US", "US:en", 10 * 24, False),
        ]
    if mode == "review_npc_report":
        return [
            ("政经权威", "政府工作报告 全文 GDP 预期目标 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, True),
            ("政经权威", "政府工作报告 扩大内需 OR 消费税 OR 投资于人 OR 居民增收 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, False),
            ("政经权威", "site:qstheory.cn when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, True),
            ("社会舆论", "两会 政府工作报告 民生 OR 就业 OR 养老 OR 教育 热议 when:7d", "zh-CN", "CN", "CN:zh-Hans", 7 * 24, False),
            ("外媒涉华", "(China OR Beijing) (NPC OR government work report OR GDP target) when:7d", "en-US", "US", "US:en", 7 * 24, False),
        ]
    if mode == "review_budget":
        return [
            ("政经权威", "中央和地方预算草案 报告 支出 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, True),
            ("政经权威", "预算报告 教育 医疗 养老 消费税 财政支出 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, False),
            ("政经权威", "site:qstheory.cn when:14d", "zh-CN", "CN", "CN:zh-Hans", 14 * 24, True),
            ("外媒涉华", "(China OR Beijing) (budget OR fiscal deficit OR stimulus spending) when:7d", "en-US", "US", "US:en", 7 * 24, False),
        ]
    # daily 默认多轨全覆盖（《求是》是半月刊，给 10 天窗口防漏刊发）
    return [
        ("政经权威", "site:qstheory.cn 经济 OR 消费 OR 内需 OR 改革 OR 平台 OR 治理 OR 调研 when:10d", "zh-CN", "CN", "CN:zh-Hans", 10 * 24, True),
        ("政经权威", "中央政治局会议 OR 国务院常务会议 OR 中央经济工作会议 OR 中央财经委员会 OR 中央深改委 when:2d", "zh-CN", "CN", "CN:zh-Hans", 48, False),
        ("政经权威", "国家发改委 OR 财政部 OR 中国人民银行 OR 商务部 OR 住建部 OR 证监会 政策 OR 发布会 when:2d", "zh-CN", "CN", "CN:zh-Hans", 48, False),
        ("宏观市场", "中国 贸易顺差 OR 进出口 OR CPI OR PPI OR 社零 OR 房地产 OR A股 OR 人民币 when:2d", "zh-CN", "CN", "CN:zh-Hans", 48, False),
        ("社会舆论", "中国 消费 OR 国补 OR 房价 OR 社保 OR 养老 OR 就业 OR 医疗 OR 教育 热议 OR 关注 when:2d", "zh-CN", "CN", "CN:zh-Hans", 48, False),
        ("社会舆论", "中国 裁员 OR 内卷 OR 民营企业 OR 新能源 OR AI OR 航展 OR 职场 引发关注 OR 热议 when:2d", "zh-CN", "CN", "CN:zh-Hans", 48, False),
        ("外媒涉华", "(China OR Beijing) (economy OR Politburo OR stimulus OR tariff OR trade OR exports OR deflation OR property OR tech OR AI) when:2d", "en-US", "US", "US:en", 48, False),
        ("外媒涉华", "中国经济 OR 政治局会议 OR 中国外贸 OR 中美关系 OR 贸易顺差 when:2d", "zh-Hans", "SG", "SG:zh-Hans", 48, False),
    ]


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
                        snippet=desc[:180] if desc and desc != raw_title else "",
                        official_direct=official_direct,
                    )
                )
    except Exception as exc:
        print(f"[抓取警告] [{track}] RSS ({query[:22]}...) 失败: {exc}", file=sys.stderr)
    return results


def collect_news_candidates(mode: str, today: datetime) -> Dict[str, List[NewsCandidate]]:
    buckets: Dict[str, List[NewsCandidate]] = {
        "政经权威": [],
        "宏观市场": [],
        "社会舆论": [],
        "外媒涉华": [],
    }

    # 1. 官媒官网直抓（新闻联播 + 人民日报三版 + 中国政府网最新政策与要闻）
    buckets["政经权威"].extend(fetch_xinwen_lianbo(today))
    buckets["政经权威"].extend(fetch_peoples_daily(today))
    buckets["政经权威"].extend(fetch_gov_cn_official(48, today))

    # 2. 多轨 RSS（含《求是》网、部委、宏观市场、社会舆论、外媒涉华）
    for track, q, hl, gl, ceid, max_age_hours, is_official in _rss_specs(mode):
        buckets.setdefault(track, []).extend(
            fetch_google_news_rss(track, q, hl, gl, ceid, max_age_hours, today, official_direct=is_official)
        )

    # 分轨配额（给足第一板块权威信息密度，同时保证二三板块多样性）
    quotas = {
        "政经权威": 42,
        "宏观市场": 14,
        "社会舆论": 24,
        "外媒涉华": 24,
    }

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
            norm = re.sub(r"[\W_]+", "", c.title.lower())[:24]
            if not norm or norm in seen_global:
                continue
            seen_global.add(norm)
            deduped.append(c)
            if len(deduped) >= quotas.get(track, 16):
                break
        final_buckets[track] = deduped
    return final_buckets


def format_candidates_for_prompt(buckets: Dict[str, List[NewsCandidate]]) -> str:
    sections: List[str] = []
    idx = 1
    for track in ("政经权威", "宏观市场", "社会舆论", "外媒涉华"):
        items = buckets.get(track) or []
        if not items:
            continue
        lines = [f"### 【候选池：{track}】（共 {len(items)} 条）"]
        for c in items:
            ts = c.published_at.strftime("%Y-%m-%d") if c.published_at else "近期"
            line = f"[{idx}] ({ts} | {c.source}) {c.title}\n    URL: {c.url}"
            if c.snippet:
                line += f"\n    摘要: {c.snippet}"
            lines.append(line)
            idx += 1
        sections.append("\n".join(lines))
    return "\n\n".join(sections) if sections else "（本轮未抓取到符合时间窗口的候选新闻。）"


def build_prompt(mode: str, today: datetime, buckets: Dict[str, List[NewsCandidate]]) -> tuple[str, str]:
    date_str = today.strftime("%Y-%m-%d")
    news_block = format_candidates_for_prompt(buckets)

    system_instruction = (
        "你是一位兼具深度政策解读力、社会洞察力与国际视野的中国宏观政经首席研究员，为用户撰写每日《中国政经政策环境与舆论早报》。\n"
        "写作铁律：\n"
        "1. 严格基于下方【分轨候选新闻池】分析，所有 URL 必须原样复制自候选池，严禁编造新闻、数据或链接。\n"
        "2. **第一板块（core_meetings）是重中之重**：不要只挑 1—2 条敷衍！请系统整合《新闻联播》、《人民日报》（头版/要闻/评论员观察）、"
        "《求是》最新重点文章与深度调研、中国政府网最新红头文件以及最新宏观经济数据，拼出完整的**“当前国内政策环境、政治周期与经济趋势拼图”**"
        "（一般输出 4—8 条，不同主题各成一条，同一事件多家重复报道再合并；涵盖高层会议、政治/人事周期信号、党报党刊舆论引导、部委/金融/基建/科技政策、宏观硬数据）。\n"
        "3. **第二板块（domestic_hotspots）与第三板块（overseas_views）同样不能只给 1 条**："
        "按【热门程度 + 重要性 + 特殊性】综合考量，各自精选 **3—5 条**不同维度的代表性内容：\n"
        "   - 国内社会舆论：覆盖消费体感、就业/企业动态、民生治理、重大产业/科技事件等（坚决过滤明星八卦、体育赛事、与国内无关的纯海外车企新闻）。\n"
        "   - 外媒涉华观察：覆盖不同海外主流媒体与多维议题（贸易顺差/出口、中美关系与关税、华尔街机构判断、科技/AI竞争、周边地缘互动等），全部用中文概括并点明“内外视角温差”。\n"
        "4. 语言凝练、直击本质、不讲官话套话：每条说清“是什么 + 背后的政策/经济含义”，避免重复堆砌。\n\n"
        + BASELINE_CONTEXT
    )

    if mode == "review_cewc":
        task_desc = (
            f"今天是 {date_str}（北京时间）。执行【节点复盘·中央经济工作会议公报】：\n"
            "第一板块以中央经济工作会议公报逐条核对五项验真尺为主，同时补充《人民日报》《新闻联播》《求是》配套定调（5—8条）；"
            "二、三板块各选 3—4 条国内舆论反响与外媒/华尔街评价；在 macro_synthesis 给出“动真格 / 未动真格”的明确判断。"
        )
    elif mode == "review_npc_report":
        task_desc = (
            f"今天是 {date_str}（北京时间）。执行【节点复盘·两会政府工作报告】：\n"
            "第一板块拆解预期目标升降、重点任务排序及官媒配套解读（5—8条）；二、三板块各选 3—4 条民生热议与外媒评价。"
        )
    elif mode == "review_budget":
        task_desc = (
            f"今天是 {date_str}（北京时间）。执行【节点复盘·中央和地方预算报告】：\n"
            "第一板块核对教育医疗养老社保“投资于人”支出增速、基建占比与消费税改革进展（5—8条）；二、三板块补充国内舆论与外媒财政评价。"
        )
    else:
        task_desc = (
            f"今天是 {date_str}（北京时间）。请基于下方【分轨候选新闻池】，整理出信息密度高、层次分明的今日《中国政经政策环境与舆论早报》：\n"
            "- **第一板块 core_meetings（核心主线，不硬限条数，建议 5—7 条）**：务必覆盖候选池中来自《新闻联播》《人民日报》（含头版/要闻/评论版）《求是》最新文章或调研、中国政府网及核心宏观数据的关键信号，帮助读者看清当前政策环境全貌（包括经济定调、政治与人事周期信号、党报党刊引导方向、硬数据）。\n"
            "- **第二板块 domestic_hotspots（3—4 条）**：综合热门程度、重要性与特殊性挑选国内真热点，配深度分析。\n"
            "- **第三板块 overseas_views（3—4 条）**：挑选不同外媒与不同切入点的涉华重磅报道，配“内外温差评析”。\n"
            "- **tldr_bullets（4—6 条）**：覆盖今日所有核心脉络，手机第一屏 30 秒看完。\n"
            "- **macro_synthesis（150—260 字）**：串联“官媒政策拼图 × 民间舆论体感 × 外媒外部视角”，形成整体判断。"
        )

    user_prompt = f"{task_desc}\n\n=== 分轨候选新闻池 ===\n{news_block}"
    return system_instruction, user_prompt


def parse_report_json(raw_text: str) -> PatrolReport:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("模型返回的 JSON 顶层结构不是对象。")
    return PatrolReport.from_dict(data)


def build_model_chain() -> List[str]:
    custom = os.environ.get("GEMINI_MODEL", "").strip()
    if not custom:
        return list(DEFAULT_MODEL_CHAIN)
    chain = [custom]
    for fallback in DEFAULT_MODEL_CHAIN:
        if fallback not in chain:
            chain.append(fallback)
    return chain


def run_gemini_analysis(
    mode: str,
    today: datetime,
    buckets: Dict[str, List[NewsCandidate]],
) -> tuple[PatrolReport, str]:
    from google import genai

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("缺少环境变量 GEMINI_API_KEY，请在 GitHub Secrets 或本地 .env 中配置。")

    total_candidates = sum(len(v) for v in buckets.values())
    if total_candidates == 0 and mode == "daily":
        return (
            PatrolReport(
                has_substantive_news=False,
                headline=f"{today.strftime('%Y-%m-%d')} 今日无新增",
                macro_synthesis="今日未抓取到实质性政经动态或重要热点。",
            ),
            "none",
        )

    system_instruction, user_prompt = build_prompt(mode, today, buckets)
    enable_search = parse_bool_env("ENABLE_GOOGLE_SEARCH", False)
    client = genai.Client(
        api_key=api_key,
        http_options={
            "retry_options": {
                "attempts": 2,
                "initial_delay": 1.0,
                "max_delay": 2.0,
            }
        },
    )

    last_err: Optional[Exception] = None
    for model in build_model_chain():
        try:
            print(f"[AI] 正在调用模型：{model}（候选新闻共 {total_candidates} 条）")
            kwargs: Dict[str, Any] = {
                "model": model,
                "system_instruction": system_instruction,
                "input": user_prompt,
                "response_format": {
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": PATROL_REPORT_SCHEMA,
                },
                "store": False,
                "timeout": 60.0,
            }
            if enable_search:
                kwargs["tools"] = [{"type": "google_search"}]

            interaction = client.interactions.create(**kwargs)
            output_text = getattr(interaction, "output_text", None)
            if not output_text:
                raise RuntimeError(f"模型 {model} 未返回文本（status={getattr(interaction, 'status', 'unknown')}）")
            return parse_report_json(output_text), model
        except Exception as exc:
            last_err = exc
            print(f"[AI警告] 模型 {model} 调用失败，尝试降级下一个模型：{exc}", file=sys.stderr)

    raise RuntimeError(f"所有候选 Gemini 模型均调用失败，最后错误：{last_err}")


def build_dry_run_report(today: datetime, empty: bool = False) -> tuple[PatrolReport, str]:
    date_str = today.strftime("%Y-%m-%d")
    if empty:
        return (
            PatrolReport(
                has_substantive_news=False,
                headline=f"{date_str} 今日无新增",
                macro_synthesis="今日无新增实质性政经动态。",
            ),
            "dry-run",
        )
    return (
        PatrolReport(
            has_substantive_news=True,
            headline="模拟早报：多源官媒全景 × 舆论 × 外媒",
            tldr_bullets=[
                "🏛️ 官媒定调：模拟整合新闻联播、人民日报与求是多维政策信号",
                "🔥 社会舆论：模拟呈现多条民生消费与行业热点",
                "🌍 外媒观察：模拟呈现多维海外涉华报道与温差评析",
            ],
            core_meetings=[
                MeetingItem(
                    channel="新闻联播",
                    event=f"{date_str} 模拟测试：顶层会议与政策定调",
                    core_content="展示核心政策增量。",
                    policy_signal="区分给钱型与动制度型。",
                    indicator_hits=["①消费税下划"],
                    source_title="新闻联播（模拟）",
                    source_url="https://tv.cctv.com/",
                )
            ],
            domestic_hotspots=[
                HotspotItem(
                    topic="模拟热点：民生与消费体感",
                    heat_tag="民生体感",
                    facts="展示国内关注焦点。",
                    analysis="关联供强需弱与收入预期。",
                    source_title="第一财经（模拟）",
                    source_url="https://www.yicai.com/",
                )
            ],
            overseas_views=[
                OverseasItem(
                    outlet="Reuters",
                    topic="模拟外媒：关注中国出口与内需分化",
                    key_points="海外机构聚焦顺差新高与内需节奏。",
                    analysis="印证外强内弱格局。",
                    source_url="https://www.reuters.com/",
                )
            ],
            macro_synthesis="本次为 Dry-Run 模拟运行。",
        ),
        "dry-run",
    )


def mode_label(mode: str) -> str:
    return {
        "daily": "政经与舆论早报",
        "review_cewc": "节点复盘·中央经济工作会议",
        "review_npc_report": "节点复盘·两会政府工作报告",
        "review_budget": "节点复盘·两会预算报告",
    }.get(mode, mode)


def render_ledger_entry(report: PatrolReport, today: datetime, mode: str, model_used: str) -> str:
    date_str = today.strftime("%Y-%m-%d")
    tag = mode_label(mode)
    header = f"## {date_str}（{tag}）"

    if not report.has_substantive_news and mode == "daily":
        return f"\n{header}\n- 今日无新增实质性政经动态或重要社会/涉华热点。\n"

    lines = [f"\n{header}"]
    if report.tldr_bullets:
        lines.append("### ⚡ 30秒速览")
        for b in report.tldr_bullets:
            lines.append(f"- {b}")
        lines.append("")

    if report.core_meetings:
        lines.append(f"### 🏛️ 一、国内政策环境与权威动态（{len(report.core_meetings)} 条）")
        for idx, item in enumerate(report.core_meetings, 1):
            lines.append(f"**{idx}. [{item.channel}] {item.event}**")
            lines.append(f"- **核心增量**：{item.core_content}")
            lines.append(f"- **政策信号**：{item.policy_signal}")
            if item.indicator_hits:
                lines.append(f"- **关联主线/验真尺**：{'、'.join(item.indicator_hits)}")
            if item.source_url:
                lines.append(f"- **来源**：[{item.source_title}]({item.source_url})")
            else:
                lines.append(f"- **来源**：{item.source_title}")
            lines.append("")

    if report.domestic_hotspots:
        lines.append(f"### 🔥 二、国内社会热点与舆论焦点（{len(report.domestic_hotspots)} 条）")
        for idx, h in enumerate(report.domestic_hotspots, 1):
            lines.append(f"**{idx}. [{h.heat_tag}] {h.topic}**")
            lines.append(f"- **事实焦点**：{h.facts}")
            lines.append(f"- **深度解读**：{h.analysis}")
            if h.source_url:
                lines.append(f"- **来源**：[{h.source_title}]({h.source_url})")
            else:
                lines.append(f"- **来源**：{h.source_title}")
            lines.append("")

    if report.overseas_views:
        lines.append(f"### 🌍 三、外媒涉华观察（{len(report.overseas_views)} 条）")
        for idx, o in enumerate(report.overseas_views, 1):
            lines.append(f"**{idx}. [{o.outlet}] {o.topic}**")
            lines.append(f"- **报道要点**：{o.key_points}")
            lines.append(f"- **温差评析**：{o.analysis}")
            if o.source_url:
                lines.append(f"- **原文**：[查看报道]({o.source_url})")
            lines.append("")

    if report.macro_synthesis:
        lines.append("### 🧭 四、政策环境与趋势综合研判")
        lines.append(f"> {report.macro_synthesis}\n")

    lines.append(f"<sub>分析模型：{model_used}</sub>\n")
    return "\n".join(lines)


def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def render_push_html(report: PatrolReport, today: datetime, mode: str, model_used: str) -> tuple[str, str]:
    """为 PushPlus 微信端生成移动端报刊级多条精排 HTML 卡片。"""
    date_str = today.strftime("%Y-%m-%d")
    weekday_cn = "一二三四五六日"[today.weekday()]
    tag = mode_label(mode)
    title = report.headline or f"{date_str} {tag}"

    stats_bar = (
        f"政经 {len(report.core_meetings)} · "
        f"舆论 {len(report.domestic_hotspots)} · "
        f"外媒 {len(report.overseas_views)}"
    )

    parts: List[str] = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Microsoft YaHei\',sans-serif;'
        'color:#1f2937;line-height:1.66;font-size:14px;max-width:680px;margin:0 auto;">',
        # 顶栏横幅
        '<div style="background:linear-gradient(135deg,#0b2239 0%,#1d4e89 100%);color:#ffffff;'
        'padding:16px 18px;border-radius:10px;margin-bottom:14px;">',
        f'<div style="font-size:11px;letter-spacing:0.8px;opacity:0.86;margin-bottom:5px;">'
        f'{_esc(tag)} · {date_str} 星期{weekday_cn} · {stats_bar}</div>',
        f'<div style="font-size:17px;font-weight:700;line-height:1.42;">{_esc(title)}</div>',
        '</div>',
    ]

    # ⚡ 30秒速览
    if report.tldr_bullets:
        parts.append(
            '<div style="background:#fffbeb;border:1px solid #fde68a;border-left:4px solid #d97706;'
            'border-radius:8px;padding:12px 14px;margin-bottom:16px;">'
            '<div style="font-size:13px;font-weight:700;color:#92400e;margin-bottom:6px;">⚡ 30秒全景速览</div>'
            '<ul style="margin:0;padding-left:18px;color:#374151;">'
        )
        for b in report.tldr_bullets:
            parts.append(f'<li style="margin-bottom:4px;">{_esc(b)}</li>')
        parts.append("</ul></div>")

    # 🏛️ 一、国内政策环境与权威动态（主线）
    if report.core_meetings:
        parts.append(
            '<div style="margin-bottom:18px;">'
            '<div style="font-size:15px;font-weight:700;color:#0f2942;border-bottom:2px solid #1d4e89;'
            'padding-bottom:5px;margin-bottom:10px;">'
            f'🏛️ 一、国内政策环境与权威动态（{len(report.core_meetings)}条 · 主线）</div>'
        )
        for idx, item in enumerate(report.core_meetings, 1):
            badges = ""
            if item.indicator_hits:
                pills = "".join(
                    f'<span style="display:inline-block;background:#dbeafe;color:#1e40af;'
                    f'font-size:11px;padding:1px 7px;border-radius:99px;margin:2px 4px 2px 0;">'
                    f'{_esc(hit)}</span>'
                    for hit in item.indicator_hits
                )
                badges = f'<div style="margin:6px 0 3px;">{pills}</div>'

            src_html = (
                f'<a href="{_esc(item.source_url)}" style="color:#1d4e89;text-decoration:none;">{_esc(item.source_title or "查看原文")} ↗</a>'
                if item.source_url
                else _esc(item.source_title)
            )
            parts.append(
                '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-left:4px solid #1d4e89;'
                'border-radius:8px;padding:11px 13px;margin-bottom:10px;">'
                '<div style="margin-bottom:6px;">'
                f'<span style="display:inline-block;background:#1d4e89;color:#ffffff;font-size:11px;'
                f'font-weight:600;padding:1px 7px;border-radius:4px;margin-right:6px;">{_esc(item.channel)}</span>'
                f'<span style="font-size:14.5px;font-weight:700;color:#0f172a;">{idx}. {_esc(item.event)}</span>'
                '</div>'
                f'<div style="margin-bottom:5px;"><span style="font-weight:600;color:#334155;">要点：</span>{_esc(item.core_content)}</div>'
                f'<div style="margin-bottom:3px;"><span style="font-weight:600;color:#1d4e89;">信号：</span>{_esc(item.policy_signal)}</div>'
                f'{badges}'
                f'<div style="font-size:11.5px;color:#64748b;margin-top:5px;">来源：{src_html}</div>'
                '</div>'
            )
        parts.append("</div>")

    # 🔥 二、国内社会热点与舆论焦点
    if report.domestic_hotspots:
        parts.append(
            '<div style="margin-bottom:18px;">'
            '<div style="font-size:15px;font-weight:700;color:#9a3412;border-bottom:2px solid #ea580c;'
            'padding-bottom:5px;margin-bottom:10px;">'
            f'🔥 二、国内社会热点与舆论焦点（{len(report.domestic_hotspots)}条）</div>'
        )
        for idx, h in enumerate(report.domestic_hotspots, 1):
            src_html = (
                f'<a href="{_esc(h.source_url)}" style="color:#c2410c;text-decoration:none;">{_esc(h.source_title or "查看报道")} ↗</a>'
                if h.source_url
                else _esc(h.source_title)
            )
            parts.append(
                '<div style="background:#fff7ed;border:1px solid #fed7aa;border-left:4px solid #ea580c;'
                'border-radius:8px;padding:11px 13px;margin-bottom:10px;">'
                '<div style="margin-bottom:6px;">'
                f'<span style="display:inline-block;background:#ea580c;color:#ffffff;font-size:11px;'
                f'font-weight:600;padding:1px 7px;border-radius:4px;margin-right:6px;">{_esc(h.heat_tag)}</span>'
                f'<span style="font-size:14.5px;font-weight:700;color:#431407;">{idx}. {_esc(h.topic)}</span>'
                '</div>'
                f'<div style="margin-bottom:5px;"><span style="font-weight:600;color:#7c2d12;">焦点：</span>{_esc(h.facts)}</div>'
                f'<div style="margin-bottom:3px;"><span style="font-weight:600;color:#c2410c;">解读：</span>{_esc(h.analysis)}</div>'
                f'<div style="font-size:11.5px;color:#78716c;margin-top:5px;">来源：{src_html}</div>'
                '</div>'
            )
        parts.append("</div>")

    # 🌍 三、外媒涉华观察
    if report.overseas_views:
        parts.append(
            '<div style="margin-bottom:18px;">'
            '<div style="font-size:15px;font-weight:700;color:#115e59;border-bottom:2px solid #0d9488;'
            'padding-bottom:5px;margin-bottom:10px;">'
            f'🌍 三、外媒涉华观察（{len(report.overseas_views)}条）</div>'
        )
        for idx, o in enumerate(report.overseas_views, 1):
            link_html = (
                f'<a href="{_esc(o.source_url)}" style="color:#0f766e;text-decoration:none;">原文链接 ↗</a>'
                if o.source_url
                else ""
            )
            parts.append(
                '<div style="background:#f0fdfa;border:1px solid #99f6e4;border-left:4px solid #0d9488;'
                'border-radius:8px;padding:11px 13px;margin-bottom:10px;">'
                '<div style="margin-bottom:6px;">'
                f'<span style="display:inline-block;background:#0f766e;color:#ffffff;font-size:11px;'
                f'font-weight:600;padding:1px 7px;border-radius:4px;margin-right:6px;">{_esc(o.outlet)}</span>'
                f'<span style="font-size:14.5px;font-weight:700;color:#134e4a;">{idx}. {_esc(o.topic)}</span>'
                '</div>'
                f'<div style="margin-bottom:5px;"><span style="font-weight:600;color:#115e59;">要点：</span>{_esc(o.key_points)}</div>'
                f'<div style="margin-bottom:3px;"><span style="font-weight:600;color:#0f766e;">温差：</span>{_esc(o.analysis)}</div>'
                f'<div style="font-size:11.5px;color:#64748b;margin-top:5px;">{link_html}</div>'
                '</div>'
            )
        parts.append("</div>")

    # 🧭 四、全景综合研判
    if report.macro_synthesis:
        parts.append(
            '<div style="background:#f1f5f9;border:1px solid #cbd5e1;border-radius:8px;'
            'padding:13px 15px;margin-bottom:14px;">'
            '<div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:6px;">🧭 四、政策环境与趋势综合研判</div>'
            f'<div style="color:#1e293b;">{_esc(report.macro_synthesis)}</div>'
            '</div>'
        )

    parts.append(
        f'<div style="text-align:center;font-size:11px;color:#94a3b8;padding-top:6px;border-top:1px dashed #e2e8f0;">'
        f'信源：新闻联播 · 人民日报 · 求是 · 中国政府网 · 社会舆论 · 国际主流媒体<br/>'
        f'分析引擎：{_esc(model_used)} · 已同步归档至《经济会议台账.md》</div>'
        '</div>'
    )
    return title, "".join(parts)


def render_push_markdown(report: PatrolReport, today: datetime, mode: str, model_used: str) -> tuple[str, str]:
    title = report.headline or f"{today.strftime('%Y-%m-%d')} {mode_label(mode)}"
    md = render_ledger_entry(report, today, mode, model_used).strip()
    return title, md


def append_to_ledger(entry_md: str, today: datetime, mode: str, force: bool = False) -> bool:
    if not LEDGER_PATH.exists():
        LEDGER_PATH.write_text("# 中国政经会议与舆论巡检台账\n", encoding="utf-8")

    content = LEDGER_PATH.read_text(encoding="utf-8")
    date_header = f"## {today.strftime('%Y-%m-%d')}（{mode_label(mode)}）"

    if date_header in content and not force:
        print(f"[台账] 已存在条目“{date_header}”，跳过重复写入（如需覆盖请设置 FORCE_RUN=true）。")
        return False

    if date_header in content and force:
        # 强制重跑时替换当天旧条目，避免同一天出现两段重复记录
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
    print(f"[推送] PushPlus HTML 早报发送成功（msg={data.get('msg')}）")


def push_serverchan(sendkey: str, title: str, content_md: str) -> None:
    resp = requests.post(
        f"https://sctapi.ftqq.com/{sendkey}.send",
        data={
            "title": title[:100],
            "desp": content_md,
        },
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
        print("[推送] 未配置推送 Token，以下为 Markdown 内容预览：")
        print("=" * 60)
        print(f"标题: {title}\n")
        print(content_md)
        print("=" * 60)
    return sent


def parse_bool_env(name: str, default: bool = False) -> bool:
    val = os.environ.get(name, "").strip().lower()
    if not val:
        return default
    return val in {"1", "true", "yes", "on"}


def main() -> int:
    parser = argparse.ArgumentParser(description="中国政经政策环境与舆论早报自动巡检 + 微信推送")
    parser.add_argument(
        "--mode",
        default=os.environ.get("PATROL_MODE", "auto"),
        choices=["auto", "daily", "review_cewc", "review_npc_report", "review_budget"],
        help="运行模式（默认 auto：按日期自动区分日常早报与三大复盘节点）",
    )
    parser.add_argument("--dry-run", action="store_true", help="模拟运行（不抓取、不调 API、默认不写台账）")
    parser.add_argument("--dry-run-empty", action="store_true", help="配合 --dry-run 模拟无新增场景")
    parser.add_argument("--write-ledger", action="store_true", help="配合 --dry-run 使用时允许写入台账")
    parser.add_argument("--test-push", action="store_true", help="立即发送一条微信排版测试卡片")
    parser.add_argument("--always-push", action="store_true", help="即使无实质动态也推送")
    parser.add_argument("--force", action="store_true", help="忽略同日去重，覆盖更新台账并推送")
    args = parser.parse_args()

    today = now_bjt()

    if args.test_push:
        report, model_used = build_dry_run_report(today, empty=False)
        title, html_body = render_push_html(report, today, "daily", model_used)
        _, md_body = render_push_markdown(report, today, "daily", model_used)
        send_notifications(title, html_body, md_body)
        return 0

    mode = resolve_mode(args.mode, today)
    always_push = args.always_push or parse_bool_env("ALWAYS_PUSH", False)
    force_run = args.force or parse_bool_env("FORCE_RUN", False)

    print(f"[启动] 当前北京时间：{today.strftime('%Y-%m-%d %H:%M:%S')} | 模式：{mode}（{mode_label(mode)}）")

    # 提前同日去重检查：若双保险定时任务第二次触发且当日已成功记录，直接 0 消耗退出
    if not args.dry_run and not force_run and LEDGER_PATH.exists():
        date_header = f"## {today.strftime('%Y-%m-%d')}（{mode_label(mode)}）"
        if date_header in LEDGER_PATH.read_text(encoding="utf-8"):
            print(f"[跳过] 台账已存在“{date_header}”，本次为兜底补跑触发，直接退出（零 API 消耗、不重复推送）。")
            return 0

    if args.dry_run:
        report, model_used = build_dry_run_report(today, empty=args.dry_run_empty)
    else:
        buckets = collect_news_candidates(mode, today)
        counts_str = " / ".join(f"{k}:{len(v)}" for k, v in buckets.items())
        print(f"[抓取] 多源候选池 -> {counts_str}")
        report, model_used = run_gemini_analysis(mode, today, buckets)

    print(
        f"[结果] model={model_used} | has_substantive_news={report.has_substantive_news} | "
        f"政经={len(report.core_meetings)} | 舆论={len(report.domestic_hotspots)} | 外媒={len(report.overseas_views)}"
    )

    entry_md = render_ledger_entry(report, today, mode, model_used)
    if not args.dry_run or args.write_ledger:
        written = append_to_ledger(entry_md, today, mode, force=force_run)
    else:
        print("[Dry-Run] 台账条目预览：\n" + entry_md)
        written = True

    should_push = report.has_substantive_news or mode != "daily" or always_push
    if not written and not force_run:
        print("[推送] 今日已处理过同模式任务，跳过重复推送。")
        return 0

    if should_push:
        title, html_body = render_push_html(report, today, mode, model_used)
        _, md_body = render_push_markdown(report, today, mode, model_used)
        send_notifications(title, html_body, md_body)
    else:
        print("[推送] 今日无实质性政经动态或重要热点，按“无事不打扰”策略仅静默记录台账，不发微信。")

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"[错误] 巡检运行失败：{exc}", file=sys.stderr)
        sys.exit(1)
