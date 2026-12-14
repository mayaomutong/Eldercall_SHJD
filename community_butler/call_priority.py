from __future__ import annotations

from dataclasses import dataclass


PRIORITY_ORDER = {"normal": 0, "important": 1, "urgent": 2}
PRIORITY_LABELS = {"normal": "普通", "important": "重点", "urgent": "紧急"}
STATE_LABELS = {"waiting": "待接单", "claimed": "跟进中", "closed": "已结束"}
WAIT_TARGETS = {"normal": 15 * 60, "important": 8 * 60}


@dataclass(frozen=True)
class RankedCall:
    case: dict
    priority: str
    score: float
    pinned: bool
    label: str
    age: int

    @property
    def wait_text(self):
        state = self.case["state"]
        if state == "closed":
            return ""
        if self.age < 60:
            elapsed = "不到 1 分钟"
        elif self.age < 3600:
            elapsed = f"{self.age // 60} 分钟"
        else:
            hours, minutes = divmod(self.age // 60, 60)
            elapsed = f"{hours} 小时 {minutes} 分钟"
        return ("已等 " if state == "waiting" else "距上次处理 ") + elapsed

    @property
    def subtitle(self):
        state = self.case["state"]
        label = " · ".join(dict.fromkeys((self.label, STATE_LABELS[state])))
        return f"{label} · {self.wait_text}" if self.wait_text else label

    @property
    def accent(self):
        colors = ((40, 101, 112), (175, 91, 27), (160, 37, 48))
        position = self.score * 2
        segment = min(1, int(position))
        fraction = position - segment
        return "#{:02x}{:02x}{:02x}".format(*(
            round(a + (b - a) * fraction) for a, b in zip(colors[segment], colors[segment + 1])
        ))


def rank_calls(cases, observed_at):
    ranked = []
    for case in cases:
        state = case["state"]
        priority = case.get("priority", "normal")
        if priority not in PRIORITY_ORDER:
            priority = "normal"
        start = case.get("updated", case["created"]) if state == "claimed" else case["created"]
        age = max(0, int(observed_at - start))
        if state == "closed":
            score, pinned, label = 0.0, False, STATE_LABELS[state]
        elif priority == "urgent":
            score, pinned, label = 1.0, True, "紧急"
        else:
            target = WAIT_TARGETS[priority]
            baseline = 0.35 if priority == "important" else 0.0
            score = min(1.0, baseline + (1 - baseline) * age / target)
            pinned = age >= target
            label = "已超时" if pinned else "重点" if priority == "important" else (
                "等候较久" if score >= 0.6 else STATE_LABELS[state]
            )
        ranked.append(RankedCall(case, priority, score, pinned, label, age))

    def order(item):
        case = item.case
        if case["state"] == "closed":
            return (2, 0, 0, 0, -case.get("updated", case["created"]), case["id"])
        return (0 if item.pinned else 1, -item.score, -PRIORITY_ORDER[item.priority],
                case["state"] != "waiting", case["created"], case["id"])

    return sorted(ranked, key=order)
