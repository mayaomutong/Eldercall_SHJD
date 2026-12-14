"""Hybrid layered intent router tailored for low-mobility seniors.

Layer 1 (<1 ms): Unanchored high-recall keyword & pattern matcher covering natural
    elderly phrasing, ASR homophones, emergency distress, caregiver calls,
    call cancellation, message dictation, and hands-free accessibility controls.
Layer 1.5 (<1 ms): Offline semantic risk scorer combining first-person physical
    distress/mobility-barrier cues with help cues (catches indirect pleas even
    without an LLM).
Layer 2 (LLM Structured JSON): When an LLM is configured, sends a compact JSON
    schema prompt for vigilant intent classification + reply in a single call,
    catching subtle/indirect requests ("药掉床底下了我够不着", "刚在卫生间滑了一下").
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

import httpx

from . import COMMUNITY
from .config import chat_endpoint
from .dialogue import WAKE_NAME, constrain

log = logging.getLogger(__name__)

WAKE_VARIANTS = r"(?:小刘|小留|小流|老刘|阿刘|阿牛)"

# Phrases that negate or quote a help/emergency mention (e.g. TV news or refusal).
_NEGATION_OR_QUOTE = re.compile(
    r"(?:不用|不要|别|勿要|勿用|不需要|不必|没必要|不想|取消|撤回|撤消|如果|假如|要是|"
    r"怎么|如何|能不能|会不会|听说|新闻里?|电视里?|手机上|别人|人家|以前|上次|去年|昨天|"
    r"差点|还好没|幸好没|并没有|没有).{0,10}"
    r"(?:联系|找|叫|喊|呼叫|通知|摔倒|跌倒|救命|帮助|帮忙|护工|护理|120|医生)"
)

_QUESTION_TAIL = re.compile(r"^(?:了[吗没呢]|过[吗没]|了吗|是谁|在哪里|在哪儿|好不好|怎么样|多少钱)")

# Emergency distress triggers (unanchored — match anywhere in the sentence).
_EMERGENCY_PATTERNS = (
    re.compile(r"救命|救救我|快来救我|快救我"),
    re.compile(r"(?:我|自己)?(?:摔倒|跌倒|滑倒|摔了一跤|摔了|倒在地上|趴在地上|起不来|爬不起来|站不起来|起不了身)(?:了|啦|啊)?"),
    re.compile(r"(?:我)?(?:喘不上气|喘不过气|呼吸困难|憋得慌|闷得慌|胸口(?:很|好)?(?:痛|疼|闷|紧)|心口(?:痛|疼)|心脏不舒服|心慌得厉害|心难受)"),
    re.compile(r"(?:我)?(?:头好晕|头很晕|头晕眼花|天旋地转|站不稳|快晕倒|要晕了|眼前发黑)"),
    re.compile(r"(?:疼死了|痛死了|好疼啊|好痛啊|流血了|出血了|动不了了|腿动不了|腿软站不稳|手脚发麻)"),
    re.compile(r"(?:快|赶紧|马上|立刻|帮我)?(?:打120|叫120|叫救护车|找医生|叫医生)"),
    re.compile(r"(?:紧急呼叫|紧急求助|快点?叫人|赶紧叫人|快叫护工|赶紧叫护工|马上叫护工|立刻叫护工|快叫护理)"),
)

_CARE_SUBJECT = (
    r"(?:社区(?:的)?)?"
    r"(?:护工|虎工|呼工|护公|护宫|护理人员|护理员|护士|护师|工作人员|社工|社区阿姨|照护员|保姆|照料员)"
    r"|社区(?:的人|人员|中心|服务)"
)

_CARE_ACTION = r"(?:帮我)?(?:联系|找|叫|喊|呼叫|通知|请|连线|接通|来|要)(?:一下|个|位|过来|上来|来一下)?"

# Unanchored direct caregiver calls: works even after fillers like "哎呀", "我现在不舒服，帮我叫个护工".
_DIRECT_CARE_CALL = re.compile(
    rf"(?:{_CARE_ACTION}|我需要|需要)(?:一下|个|位)?(?:{_CARE_SUBJECT})"
    rf"|(?:{_CARE_SUBJECT})(?:过来|来一下|上来|帮我|在哪)"
)

_NEED_HELP_CALL = re.compile(
    r"(?:我需要帮助|我需要帮忙|需要人帮忙|需要帮助|我要帮助|帮帮我|快来帮我|快帮帮我|帮我一下|"
    r"叫个人来帮我|叫人来帮我|叫人过来|找人来帮我|找个人来|有人能帮我吗|有人吗帮我一下|快来人|"
    r"扶我一下|扶我起来|拉我一把|我一个人弄不了|我起不了床|帮我下床|我想上厕所帮我叫人|联系社区)"
)

_IMPORTANT_MODIFIER = re.compile(r"急|马上|立刻|赶紧|尽快|快点|不舒服|难受|痛|疼|晕|扶我|下床|上厕所|腿软|发抖")

# L1.5 offline semantic risk cues (first-person distress/barrier + help/action need).
_DISTRESS_CUE = re.compile(
    r"不舒服|不太舒服|难受|好疼|好痛|头晕|发抖|没力气|站不稳|腿软|起不来|动不了|"
    r"弯不下腰|够不着|拿不到|药掉了|药找不到|下不了床|上不了厕所|害怕|一个人怕|滑了一下|磕到了|碰伤"
)
_HELP_NEED_CUE = re.compile(r"帮|扶|拉|叫|喊|找|来|联系|护|阿姨|社区|一下|过来|看看|怎么办")

# Vigilance trigger for L2 LLM structured classification (broad safety net).
_VIGILANCE_CUE = re.compile(
    r"护|救|帮|扶|拉|摔|跌|滑|倒|晕|痛|疼|闷|喘|难受|不舒服|发抖|害怕|药|床|厕所|"
    r"叫人|找人|阿姨|医生|医院|社区|联系|转告|留言|取消|不用来|大声|小声|慢一点|再说一遍|听不清"
)

_CARE_CANCEL = re.compile(
    r"(?:取消呼叫|撤回呼叫|不用叫(?:护工|护理人员|护理员|人|社区)?了|"
    r"不要叫(?:护工|护理人员|护理员|人|社区)?了|别叫(?:护工|护理人员|护理员|人|社区)?了|"
    r"不用联系(?:社区|护工|护理人员)?了|刚才误触了|刚才叫错了|不用过来了)"
)

# Elder Safety Protection Guardrail: seniors CANNOT delete/disable/modify locked
# medication or health reminders via voice (requires caregiver/guardian authorization).
_PROTECTED_DELETE_OR_ALTER = re.compile(
    r"(?:删掉?|删除|去掉|移除|取消|关闭|关掉|停掉|不要再|别再|以后别|以后不要|更改|修改|改一下|换掉|减半|少吃|停药|不吃了)"
    r".{0,10}(?:用药|吃药|服药|降压药|药量|剂量|药品|药物|用药提醒|吃药提醒|健康提醒|用药计划|提醒计划|所有提醒|日程)"
    r"|(?:用药|吃药|服药|降压药|用药提醒|吃药提醒|健康提醒|用药计划|提醒计划)"
    r".{0,10}(?:删掉?|删除|去掉|取消|关闭|停掉|改一下|改成|减半|别提醒|不用提醒|不要提醒)"
)

_SCHEDULE_ACK = re.compile(
    rf"^{WAKE_VARIANTS}?(?:好的?|嗯|行|我知道了?|知道了|收到|明白|"
    r"我?(?:已经)?(?:吃过|吃了|吃好|服过|服了|喝过|喝了|喝完|做完|完成|打过卡)(?:药|水|饭)?(?:了|啦|咯|哈)?)(?:谢谢|辛苦了)?$"
)

_SCHEDULE_SNOOZE = re.compile(
    r"(?:过一会儿|过会儿|等一会儿|等会儿|待会儿|稍后|十分钟后|10分钟后|晚一点|一会儿再)(?:再)?(?:提醒|叫我|吃|喝|说)"
)

_DICTATED_CARE_MESSAGE = re.compile(
    rf"(?:{WAKE_VARIANTS}[，,:\s]*)?"
    r"(?:告诉社区|告诉护工|告诉护理人员|告诉护理员|跟社区说|跟护工说|跟护理人员说|跟护理员说|"
    r"帮我转告社区|帮我转告护工|转告护工|转告社区|给护工留言|给社区留言|发给护工|发给社区)"
    r"[，,:：\s]*(.+)"
)

_LOCAL_CONTROLS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("repeat", re.compile(r"(?:再说一遍|再讲一遍|重复一遍|重复一下|没听清|刚才说什么|刚才说的什么)"), ""),
    ("volume_up", re.compile(r"(?:大声一点|大声点|声音大一点|声音调大|音量调大|放大声音|听不见|声音太小)"), "好的，我把声音调大一点。"),
    ("volume_down", re.compile(r"(?:小声一点|小声点|声音小一点|声音调小|音量调小|轻一点说|声音太大)"), "好的，我把声音调轻一点。"),
    ("speed_slower", re.compile(r"(?:说慢一点|讲慢一点|慢一点说|慢点说|语速慢一点|语速调慢|说得太快)"), "好的，我放慢语速慢慢说。"),
    ("speed_normal", re.compile(r"(?:正常语速|恢复语速|说快一点|语速正常)"), "好的，已恢复正常语速。"),
    ("captions_large", re.compile(r"(?:打开大字幕|放大字幕|字大一点|字幕大一点)"), "好的，已为你开启大字幕。"),
    ("captions_normal", re.compile(r"(?:缩小字幕|标准字幕|字小一点)"), "好的，已切换为标准字幕。"),
)


@dataclass(frozen=True)
class IntentResult:
    kind: str  # "care_urgent" | "care_call" | "care_cancel" | "care_message" | "local_control" | "chat" | "none"
    priority: str = "normal"  # "normal" | "important" | "urgent"
    reply: str = ""
    local_action: str = ""
    care_text: str = ""
    bypass_alone: bool = False
    source: str = "rule"  # "rule" | "risk" | "llm"
    confidence: float = 1.0


def clean_plain(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?；;:：]+", "", text or "")


def needs_llm_vigilance(text: str) -> bool:
    """Return True if utterance contains subtle care/safety/control cues worth LLM JSON verification."""
    return bool(_VIGILANCE_CUE.search(clean_plain(text)))


def classify_intent(text: str, *, conversation: bool = True) -> IntentResult:
    """Classify actionable senior commands via L1 keywords + L1.5 offline risk scorer (<1 ms)."""
    raw = (text or "").strip()
    plain = clean_plain(raw)
    if not plain:
        return IntentResult("none")

    # 0. Elder protection guardrail: voice channel MUST NEVER delete or alter medication/health reminders.
    if _PROTECTED_DELETE_OR_ALTER.search(plain):
        return IntentResult(
            kind="protected_refusal",
            care_text=raw[:160],
            reply="用药和健康提醒是家人与社区为您确认好的，为了您的安全，不能通过语音直接删除或修改。如果身体不舒服想调整，我可以帮您联系护工或转告家人。",
            bypass_alone=True,
            source="guardrail",
            confidence=1.0,
        )

    # 1. Explicit call cancellation takes precedence over call keywords.
    if _CARE_CANCEL.search(plain):
        return IntentResult(
            kind="care_cancel",
            reply="好的，已帮你取消这次呼叫。有需要随时叫我。",
            bypass_alone=True,
        )

    # 2. Dictated message to caregiver / community.
    dictated = _DICTATED_CARE_MESSAGE.search(raw)
    if dictated:
        message = dictated.group(1).strip("，,：: ")
        if message:
            return IntentResult(
                kind="care_message",
                care_text=message[:160],
                reply="已将你的话发给社区。",
                bypass_alone=True,
            )

    # 3. Negation or third-party quoting guard (e.g. "不用叫社区护理人员", "新闻说有人摔倒").
    if _NEGATION_OR_QUOTE.search(plain):
        return IntentResult("none")

    # 4. Emergency distress (life safety): immediate urgent dispatch, never blocked by TV/visitor noise.
    for pattern in _EMERGENCY_PATTERNS:
        match = pattern.search(plain)
        if match and not _QUESTION_TAIL.match(plain[match.end():]):
            return IntentResult(
                kind="care_urgent",
                priority="urgent",
                care_text=raw[:160],
                reply="已紧急呼叫社区护工！请先保持不动、平稳呼吸，护工马上联系你。",
                bypass_alone=True,
            )

    # 5. Direct caregiver / community assistance request (unanchored for natural elderly phrasing).
    match = _DIRECT_CARE_CALL.search(plain) or _NEED_HELP_CALL.search(plain)
    if match and not _QUESTION_TAIL.match(plain[match.end():]):
        priority = "important" if _IMPORTANT_MODIFIER.search(plain) else "normal"
        reply = (
            "已为你优先呼叫社区护工。请先安心等待，护工接单后我会马上告诉你。"
            if priority == "important"
            else "已发送呼叫。社区护理人员接单后，我会告诉你。"
        )
        return IntentResult(
            kind="care_call",
            priority=priority,
            care_text=raw[:160],
            reply=reply,
            bypass_alone=True,
        )

    # 6. L1.5 Offline semantic risk scorer: indirect distress + help need (e.g., "药掉地上我弯不下腰帮我一下").
    if _DISTRESS_CUE.search(plain) and _HELP_NEED_CUE.search(plain):
        urgent_hit = bool(re.search(r"摔|跌|滑|倒|喘|胸|心|晕|流血|动不了|起不来", plain))
        priority = "urgent" if urgent_hit else "important"
        reply = (
            "听起来你现在不太安全，我已紧急呼叫社区护工，请先不要乱动！"
            if urgent_hit
            else "听起来你需要帮忙，我已帮你优先呼叫社区护工，请先安心坐好。"
        )
        return IntentResult(
            kind="care_urgent" if urgent_hit else "care_call",
            priority=priority,
            care_text=raw[:160],
            reply=reply,
            bypass_alone=True,
            source="risk",
            confidence=0.88,
        )

    # 7. Hands-free local accessibility controls (in interactive household conversation mode).
    if conversation:
        if _SCHEDULE_SNOOZE.search(plain):
            return IntentResult(
                kind="schedule_snooze",
                reply="好的，我十分钟后再轻声提醒您一次。",
                bypass_alone=True,
            )
        if _SCHEDULE_ACK.match(plain):
            return IntentResult(
                kind="schedule_ack",
                reply="好的，已为您记录完成。照顾好自己哦。",
                bypass_alone=True,
            )
        for action, pattern, reply in _LOCAL_CONTROLS:
            if pattern.search(plain) and len(plain) <= 18:
                return IntentResult(
                    kind="local_control",
                    local_action=action,
                    reply=reply,
                    bypass_alone=True,
                )

    return IntentResult("none")


def _extract_json_object(raw: str) -> dict | None:
    cleaned = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.S)
    candidate = fence.group(1) if fence else cleaned
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(candidate[start:end + 1])
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def classify_intent_with_llm(
    text: str,
    config: dict,
    *,
    member: dict | None = None,
    alone: bool = True,
    history=(),
) -> IntentResult | None:
    """L2 Structured JSON intent classifier + reply generator using the configured LLM.

    Returns an IntentResult when the model responds with valid structured JSON,
    or None if no LLM is configured or the request fails (graceful fallback).
    """
    llm_url = (config or {}).get("llm_url")
    if not llm_url:
        return None
    try:
        api_key = config.get("llm_api_key") or ""
        endpoint, local = chat_endpoint(llm_url, api_key)
    except ValueError:
        return None

    system = (
        f"你是{COMMUNITY}社区管家“{WAKE_NAME}”的高警惕意图识别与陪伴大脑，服务低行动力老人。"
        "你必须只输出一个合法 JSON 对象，不要输出任何额外解释或 Markdown。"
        "字段如下：\n"
        '{"intent":"care_urgent|care_call|care_cancel|care_message|local_control|chat|listen",'
        '"priority":"urgent|important|normal",'
        '"confidence":0.0,'
        '"care_summary":"若需呼叫或转达护工则填简短中文摘要，否则为空字符串",'
        '"local_action":"none|volume_up|volume_down|speed_slower|speed_normal|repeat|captions_large|captions_normal",'
        '"reply":"给老人的冷静温柔中文回复，最多3句且100字以内；若只是旁白无需回复则为空字符串"}\n'
        "判定原则：\n"
        "1. 老人表达摔倒、胸闷、喘不上气、头晕、剧痛、起不来、求救等危险信号 -> intent=care_urgent, priority=urgent。\n"
        "2. 老人表达需要护工/护理/帮助/扶一下/拿药/上厕所/行动不便求助 -> intent=care_call。\n"
        "3. 若句中明确否定（不用叫/别叫）或转述电视新闻别人摔倒 -> 不要误报，用 chat 或 listen。\n"
        "4. 要求调大/调小音量、放慢语速、再说一遍 -> intent=local_control 并填对应 local_action。\n"
        "5. 老人聊日常家常（天气、吃饭、睡眠、心情、电视戏曲、家人趣事等）-> intent=chat，自然温暖地接话陪伴。\n"
        "6. 不编造传感器状态（绝不宣称已检测炉火或门锁）。"
    )
    if local and member and alone:
        profile = (member.get("profile") or "").strip()[:300]
        system += "\n当前已核验老人资料：" + json.dumps({"name": member["name"], "profile": profile}, ensure_ascii=False)

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    payload = {
        "model": config.get("llm_model", "local"),
        "messages": [{"role": "system", "content": system}, *history[-4:], {"role": "user", "content": text}],
        "max_tokens": 220,
        "temperature": 0.1,
        "stream": False,
    }
    try:
        with httpx.Client(timeout=12, trust_env=not local) as client:
            response = client.post(endpoint, headers=headers, json=payload)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, IndexError, KeyError, ValueError, TypeError) as err:
        log.debug("L2 LLM intent call skipped (%s)", type(err).__name__)
        return None

    data = _extract_json_object(content)
    if not data:
        return None

    intent = str(data.get("intent", "none")).strip()
    priority = str(data.get("priority", "normal")).strip()
    if priority not in ("normal", "important", "urgent"):
        priority = "normal"
    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    reply_raw = str(data.get("reply") or "").strip()
    reply = constrain(reply_raw) if reply_raw else ""
    summary = str(data.get("care_summary") or text).strip()[:160]
    local_action = str(data.get("local_action") or "none").strip()

    if intent == "care_urgent" and confidence >= 0.65:
        return IntentResult(
            kind="care_urgent", priority="urgent", care_text=summary,
            reply=reply or "已紧急呼叫社区护工！请先保持不动，护工马上联系你。",
            bypass_alone=True, source="llm", confidence=confidence,
        )
    if intent == "care_call" and confidence >= 0.68:
        return IntentResult(
            kind="care_call", priority=priority, care_text=summary,
            reply=reply or "已为你呼叫社区护工。接单后我会马上告诉你。",
            bypass_alone=True, source="llm", confidence=confidence,
        )
    if intent == "care_cancel" and confidence >= 0.72:
        return IntentResult(
            kind="care_cancel", reply=reply or "好的，已帮你取消这次呼叫。",
            bypass_alone=True, source="llm", confidence=confidence,
        )
    if intent == "care_message" and confidence >= 0.70 and summary:
        return IntentResult(
            kind="care_message", care_text=summary,
            reply=reply or "已将你的话转达给社区护工。",
            bypass_alone=True, source="llm", confidence=confidence,
        )
    if intent == "local_control" and local_action not in ("", "none") and confidence >= 0.70:
        return IntentResult(
            kind="local_control", local_action=local_action, reply=reply,
            bypass_alone=True, source="llm", confidence=confidence,
        )
    if intent == "chat" and reply:
        return IntentResult(kind="chat", reply=reply, source="llm", confidence=confidence)
    return IntentResult(kind="none", source="llm", confidence=confidence)


def assistance_requested(text: str) -> bool:
    """Backward-compatible boolean helper used by coordination and tests."""
    result = classify_intent(text, conversation=True)
    return result.kind in ("care_urgent", "care_call")
