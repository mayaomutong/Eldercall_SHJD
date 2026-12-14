import re
from dataclasses import dataclass


RELATION = r"女儿|儿子"
NAME = r"[\u3400-\u9fff·]{1,8}"
STATEMENT = re.compile(rf"(?:请?记住[，,:： ]*)?我(?:的)?(?P<relation>{RELATION})叫(?P<name>{NAME})")
CORRECTION = re.compile(
    rf"(?:更正一下|刚才说错了|我说错了)[，,:： ]*我(?:的)?(?P<relation>{RELATION})叫(?P<name>{NAME})"
)
REPLACEMENT = re.compile(
    rf"我(?:的)?(?P<relation>{RELATION})(?:不叫|不是叫)(?P<old_name>{NAME})[，, ]+(?:叫|是叫)(?P<name>{NAME})"
)
QUESTION = re.compile(
    rf"(?:请问|你(?:还)?记得|你知道|告诉我)?[，, ]*"
    rf"我(?:的)?(?P<relation>{RELATION})(?:(?:的)?名字(?:是|叫)(?:什么|啥)|叫(?:什么|啥)(?:名字)?)(?:吗|么|呢|来着)?"
)
NON_NAMES = ("什么", "谁", "不叫", "没有", "帮我", "叫啥", "去了", "说过")


@dataclass(frozen=True)
class FamilyName:
    relation: str
    name: str
    correction: bool = False
    old_name: str | None = None

    @property
    def kind(self):
        return f"family_name:{self.relation}"

    @property
    def text(self):
        return f"我{self.relation}叫{self.name}"


def family_name_statement(text):
    text = text.strip().rstrip("。！!")
    for pattern in (REPLACEMENT, CORRECTION, STATEMENT):
        match = pattern.fullmatch(text)
        if match:
            fields = match.groupdict()
            name = fields["name"]
            if name in ("啥", "什么", "谁", "过来", "一下") or any(word in name for word in NON_NAMES):
                return None
            return FamilyName(**fields, correction=pattern is not STATEMENT)
    return None


def family_name_question(text):
    match = QUESTION.fullmatch(text.strip().rstrip("。！？!?"))
    return match["relation"] if match else None
