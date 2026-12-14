"""Fictional households, residents and service history for the shared database."""
from __future__ import annotations

import time
from random import Random

from .care import Care
from .coordination import DEFAULT_COMMUNITY
from .store import uid


COMMUNITIES = (
    ("挪德卡莱", 34, 6, 7, 4),
    ("兰汀里", 22, 7, 3, 4),
    ("清榆坊", 16, 5, 2, 0),
    ("栖桥苑", 10, 6, 0, 0),
    ("松窗里", 7, 5, 0, 0),
)
SURNAMES = "沈周陆徐顾钱吴朱曹张杨陈罗蒋陶高"
ELDER_NAMES = ("秀云", "玉华", "桂珍", "月琴", "美芳", "淑珍", "惠兰", "海琴",
               "建国", "永年", "志平", "国良", "德明", "福生", "振华", "连生")
CARER_NAMES = ("晓敏", "文清", "晨雨", "嘉宁", "思远", "亦凡", "若兰")
ACTIVITIES = ("练书法", "在楼下散步", "听沪剧", "种阳台花草", "读报", "下象棋", "参加合唱", "做手工")
PLANS = ("周五想去看看社区的书画活动。", "明天打算和家里人去社区食堂吃午饭。",
         "想问问下周的沪剧活动几点开始。", "周末准备把阳台的花换个盆。")
REQUESTS = (
    "想确认下午的上门探访时间。", "想预约这周的活动室。", "想问一下社区助餐的取餐时间。", "想请社区帮忙看一下活动通知。",
    "想确认明天的便民服务安排。", "想报名周末的书画活动。", "想让护理人员回个话。", "想问社区阅览室几点开门。",
)


def seed(coordinator):
    rng = Random(260120)
    now = time.time()
    for index, (name, households, carers, waiting, claimed) in enumerate(COMMUNITIES):
        community_id = DEFAULT_COMMUNITY if index == 0 else coordinator.add_community(name)["id"]
        store = coordinator.stores[community_id]
        records = []
        for number in range(carers):
            carer_name = SURNAMES[(index * 3 + number) % len(SURNAMES)] + CARER_NAMES[number]
            if index == 0 and number == 0:
                with store.db() as db:
                    db.execute("UPDATE role_access SET name=? WHERE id='local-care'", (carer_name,))
                records.append({"id": "local-care", "name": carer_name, "token": None})
            else:
                records.append(coordinator.issue("care", community_id, carer_name))
        with coordinator.root.db() as db:
            profiles = (
                ("白班 08:00–16:00", "例行探访"), ("早班 07:00–15:00", "助餐协调"),
                ("晚班 14:00–22:00", "家庭联络"), ("日间 09:00–17:00", "活动接待"),
                ("白班 08:00–16:00", "设备协助"), ("机动", "临时探访"), ("晚班 14:00–22:00", "社区回访"),
            )
            db.executemany("INSERT INTO care_profiles VALUES(?,?,?)",
                           [(record["id"], *profile) for record, profile in zip(records, profiles)])
        for number in range(households):
            surname = SURNAMES[(number + index * 4) % len(SURNAMES)]
            location = f"{name} {number // 8 + 1} 栋 {number % 8 + 1:02d} 室"
            device = store.create_device(f"{surname}家 · {number + 1:02d}户", location)
            seed_household(store, device, number, index, rng, now, records, waiting, claimed)
        for group in range(2):
            store.add_memory("想问一下明天社区活动的报名方式。" if group == 0 else "刚回来，晚些时候再和你说。",
                             None, "voice", captured=now - (group + 1) * 1800, confirmed=False, kind="overlap")


def seed_household(store, device, number, community_index, rng, now, carers, waiting, claimed):
    device_id, location = device["device_id"], device["location"]
    resident_count = (2, 1, 2, 3, 2, 1, 3)[number % 7]
    for resident in range(resident_count):
        surname = device["name"][0] if resident == 0 else SURNAMES[(number + resident * 5 + community_index) % len(SURNAMES)]
        name = surname + ELDER_NAMES[(number // len(SURNAMES) + number + resident * 5 + community_index * 2) % len(ELDER_NAMES)]
        age = rng.randint(63, 89)
        interest = rng.choice(ACTIVITIES)
        spoken = ("沪语，能用普通话交流", "普通话，日常也听沪语", "普通话与沪语")[rng.randrange(3)]
        member = store.create_member(name, f"{age} 岁。常用语言：{spoken}。平时喜欢{interest}。", household_id=device_id)
        relation = "女儿" if resident % 2 == 0 else "儿子"
        child = SURNAMES[(number + community_index) % len(SURNAMES)] + ("小宁", "小岚", "小航", "晓禾")[(number + resident) % 4]
        remembered = (
            (f"喜欢{interest}，习惯在上午参加社区活动。", "admin", "fact", True),
            (f"我{relation}叫{child}。", "admin" if number % 3 else "voice", f"family_name:{relation}", number % 3 != 0),
            (f"今天上午{interest}，午饭前回家了。", "voice", "self_report", False),
            (PLANS[(number + resident) % len(PLANS)], "voice", "plan", False),
        )
        for order, (narrative, source, kind, verified) in enumerate(remembered):
            store.add_memory(narrative, member["id"], source, device_id, location, now - order * 7200 - number * 60,
                             confirmed=verified, kind=kind)
    with store.db() as db:
        if number % 7 != 6:
            db.execute("UPDATE devices SET last_seen=? WHERE id=?", (now - 300 - number * 40, device_id))
        session_id = uid()
        db.execute("INSERT INTO sessions(id,device_id,active,created,last_seen) VALUES(?,?,0,?,?)",
                   (session_id, device_id, now - 86400, now - 1200))
        db.executemany("INSERT INTO turns(id,device_id,session_id,status,created) VALUES(?,?,?,'done',?)",
                       [(uid(), device_id, session_id, now - turn * 480 - 1200) for turn in range(rng.randint(3, 42))])
        for state in (["closed"] if number % 3 == 0 else []) + (
                ["waiting"] if number < waiting else ["claimed"] if number < waiting + claimed else []):
            opened = now - (86400 if state == "closed" else 180) - number * 23
            assignee = carers[(number - waiting) % len(carers)] if state != "waiting" else {}
            case = uid()
            db.execute("INSERT INTO care_cases(id,device_id,state,assignee,assignee_name,created,updated) VALUES(?,?,?,?,?,?,?)",
                       (case, device_id, state, assignee.get("id"), assignee.get("name"), opened, opened))
            Care.add_message(db, case, "family", "家庭端", REQUESTS[number % len(REQUESTS)], opened)
            if state != "waiting":
                Care.add_message(db, case, "care", assignee["name"], "收到，我来帮您确认。", opened + 20)
            if state == "closed":
                Care.add_message(db, case, "care", assignee["name"], "已沟通确认，这次联系结束。", opened + 180)


