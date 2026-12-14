"""Lightweight local Hybrid RAG for community notices, activities, elder-friendly shops,
and authoritative public safety education (anti-fraud, fire/gas, escape, senior rights).

Runs 100% locally on CPU with zero extra vector-DB server required:
- Filters strictly to published & non-expired entries (valid_until).
- Scores via Chinese character bigram overlap + keyword affinity + category boost.
- Formats source-attributed, elderly-friendly spoken responses (<=3 sentences, <=100 chars).
"""
from __future__ import annotations

import re
import time
from datetime import datetime

from .dialogue import constrain

ARTICLE_CATEGORIES: dict[str, tuple[str, str]] = {
    "notice": ("街道通知", "#2460a8"),
    "activity": ("社区活动", "#187a60"),
    "merchant": ("适老商户", "#7c52a8"),
    "safety_fraud": ("反诈防骗", "#c0353a"),
    "safety_fire": ("用火用电", "#c7681c"),
    "safety_escape": ("应急逃生", "#b54224"),
    "safety_rights": ("权益保护", "#2e6b7a"),
}

_CATEGORY_HINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("safety_fraud", re.compile(r"诈骗|骗子|防骗|反诈|转账|安全账户|验证码|公检法|派出所|中奖|冒充|电信|链接|刷单|保健品骗")),
    ("safety_fire", re.compile(r"用火|用电|燃气|煤气|天然气|漏气|电热毯|取暖器|插线板|电瓶车|充电|灶|火灾预防|防火")),
    ("safety_escape", re.compile(r"着火|起火|火灾|逃生|浓烟|湿毛巾|电梯|119|消防|火情")),
    ("safety_rights", re.compile(r"权益|维权|保健品|理财|高息|退货|投诉|12315|消费|法律|被骗钱")),
    ("activity", re.compile(r"活动|义诊|测血压|测血糖|中医|沪剧|评弹|茶话会|书画|讲座|排练|什么时候有|最近有什么")),
    ("merchant", re.compile(r"食堂|助餐|敬老餐|理发|剪头|商户|便民|超市|送餐|上门理发|优惠|敬老卡")),
    ("notice", re.compile(r"通知|公告|街道|居委会|供暖|降温|停水|停电|防寒|提示")),
)

_RAG_TRIGGER = re.compile(
    r"活动|通知|公告|义诊|测血压|沪剧|评弹|茶话会|食堂|助餐|理发|剪头|商户|便民|"
    r"诈骗|骗子|防骗|反诈|转账|验证码|公检法|保健品|理财|维权|权益|"
    r"着火|起火|火灾|逃生|浓烟|消防|燃气|煤气|漏气|用火|用电|电热毯|取暖器|安全宣传|安全提醒"
)


def _bigrams(text: str) -> set[str]:
    clean = re.sub(r"[^\u3400-\u9fff0-9a-zA-Z]+", "", (text or "").lower())
    if not clean:
        return set()
    grams = set(clean)
    for i in range(len(clean) - 1):
        grams.add(clean[i:i + 2])
    return grams


class CommunityRAG:
    """Zero-latency local RAG retriever & authoritative spoken responder."""

    def __init__(self, store):
        self.store = store

    @staticmethod
    def is_knowledge_query(text: str) -> bool:
        return bool(_RAG_TRIGGER.search(text or ""))

    def search(self, query: str, *, top_k: int = 3, include_expired: bool = False, now: float | None = None) -> list[dict]:
        now = now if now is not None else time.time()
        articles = self.store.knowledge_articles(include_archived=False)
        q_grams = _bigrams(query)
        hinted_cats = {cat for cat, pat in _CATEGORY_HINTS if pat.search(query or "")}
        scored = []
        for art in articles:
            valid_until = art.get("valid_until")
            if not include_expired and valid_until is not None and valid_until < now:
                continue
            title_g = _bigrams(art["title"])
            sum_g = _bigrams(art.get("summary", ""))
            body_g = _bigrams(art.get("content", ""))
            loc_g = _bigrams(art.get("event_location", ""))
            score = (
                3.2 * len(q_grams & title_g)
                + 2.0 * len(q_grams & sum_g)
                + 1.0 * len(q_grams & body_g)
                + 1.6 * len(q_grams & loc_g)
            )
            if art["category"] in hinted_cats:
                score += 6.5
            # Slightly prefer freshly updated authoritative articles.
            age_days = max(0.0, (now - art.get("updated", now)) / 86400.0)
            score += max(0.0, 1.0 - age_days / 60.0)
            if score >= 5.0:
                scored.append((score, art))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [art for _, art in scored[:top_k]]

    def answer(self, query: str, *, now: float | None = None) -> tuple[str, dict | None]:
        hits = self.search(query, top_k=2, now=now)
        if not hits:
            return "", None
        top = hits[0]
        source = top.get("source_org") or "社区服务中心"
        summary = (top.get("summary") or top.get("content") or "").strip()
        parts = [f"根据{source}信息："]
        if summary:
            parts.append(summary)
        else:
            parts.append(top["title"])
            if top.get("event_time"):
                parts.append(f"时间：{top['event_time']}。")
            if top.get("event_location"):
                parts.append(f"地点：{top['event_location']}。")
        spoken = constrain("".join(parts))
        updated_str = datetime.fromtimestamp(top.get("updated", time.time())).strftime("%m-%d")
        meta = {
            "article_id": top["id"],
            "title": top["title"],
            "category": top["category"],
            "source_org": source,
            "updated": updated_str,
        }
        return spoken, meta
