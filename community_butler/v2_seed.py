"""Initial authoritative community, public safety, health tag, and schedule seed data.

Called lazily only when V2 tables are empty on a pilot/demo database so real
administrator edits are never overwritten.
"""
from __future__ import annotations

import time


DEFAULT_ARTICLES = (
    {
        "category": "safety_fraud",
        "title": "老年人防电信诈骗核心提醒：公检法绝不要求转账",
        "summary": "凡是自称公安、检察院或法院要求转账到所谓安全账户，或索要短信验证码的，一律是诈骗，请立刻挂断并联系社区护工或家人核实。",
        "content": "公安机关提醒：公检法办案绝不会通过电话要求老年人转账汇款、下载陌生共享屏幕软件或提供银行卡验证码。遇到自称“医保卡异常”“孙子出事急需用钱”“免费领鸡蛋买高价保健品”等情况，做到不轻信、不透露、不转账，有疑问随时拨打反诈专线 96110 或呼叫社区工作人员核实。",
        "source_org": "公安反诈宣传中心",
        "broadcast_enabled": True,
    },
    {
        "category": "safety_fire",
        "title": "居家用火用电与燃气安全须知",
        "summary": "做饭不离人，用完燃气先关灶前阀；电热毯和取暖器睡前务必断电，不要在楼道堆放纸箱杂物或给电瓶车充电。",
        "content": "消防部门提醒：老年人居家烧水做饭切忌长时间离开厨房；闻到燃气异味时，切勿开关任何电器或打火机，应迅速关闭燃气总阀、轻开窗户通风并撤到室外联系物业或拨打 119。插线板不要超负荷串联大功率电器，出门前记得检查炉火与电源。",
        "source_org": "社区消防安全工作站",
        "broadcast_enabled": True,
    },
    {
        "category": "safety_escape",
        "title": "居家突发火情应急逃生指南",
        "summary": "遇火情保持冷静，小火速逃不贪财物；浓烟时用湿毛巾捂口鼻弯腰低姿逃生，切勿乘坐电梯；若门外浓烟滚滚应固守待援并湿布堵门缝。",
        "content": "消防逃生提示：发现火情第一时间大声呼救并拨打 119，同时通过家庭端喊“救命”通知社区护工。开门前先用手背试探门把手温度，若发烫切勿盲目开门，用浸湿的毛巾衣物堵住门缝，到靠窗通风处挥舞鲜艳衣物求救。",
        "source_org": "街道应急管理办公室",
        "broadcast_enabled": False,
    },
    {
        "category": "safety_rights",
        "title": "老年人消费与合法权益保护提示",
        "summary": "购买保健品和养老服务项目要与子女商量，切勿轻信“高息理财”或“包治百病”宣传，保留票据遇到侵权可拨打 12315 或找社区调解。",
        "content": "街道司法所提醒：老年人享有财产自主权与消费知情权。面对“免费旅游”“专家义诊推销天价器械”“高回报养老投资”等活动务必保持警惕，不现场签字大额付款，可随时通过社区法律顾问免费咨询。",
        "source_org": "街道司法与老龄办",
        "broadcast_enabled": False,
    },
    {
        "category": "activity",
        "title": "本周三上午社区免费测血压与中医义诊",
        "summary": "本周三上午 9 点到 11 点半，在社区一楼综合活动室开展免费测血压、测血糖和中医把脉咨询，行动不便老人可联系护工陪同。",
        "content": "为关怀社区高龄及慢病长者，街道卫生服务中心联合社区举办义诊活动。请携带既往病历或常用药盒方便医生参考；低行动力老人可提前通过家庭端呼叫护工预约轮椅接送。",
        "source_org": "挪德卡莱居委会",
        "event_time": "本周三 09:00–11:30",
        "event_location": "社区一楼综合活动室",
        "participation": "直接前往或语音呼叫社区护工预约陪同",
        "valid_days": 14,
        "broadcast_enabled": True,
    },
    {
        "category": "activity",
        "title": "周五下午银龄沪剧评弹茶话会",
        "summary": "本周五下午 2 点在社区二楼书画茶室举办银龄沪剧评弹欣赏会，免费提供热茶点心，欢迎爱听戏的叔叔阿姨来坐坐。",
        "content": "活动邀请社区戏曲志愿队现场清唱经典选段，现场备有无糖茶点与无障碍座椅，欢迎居民结伴参加。",
        "source_org": "社区文化活动中心",
        "event_time": "本周五 14:00–16:00",
        "event_location": "社区二楼书画茶室",
        "participation": "免报名直接入场，也可请护工协助登记",
        "valid_days": 14,
        "broadcast_enabled": False,
    },
    {
        "category": "merchant",
        "title": "周边适老商户：社区长者助餐食堂与上门理发",
        "summary": "社区北门长者食堂每天 11 点供应低盐软烂敬老套餐，持敬老卡立减 3 元；每月 10 号、25 号适老理发店支持低行动力老人预约上门理发。",
        "content": "1. 社区长者食堂（北门 50 米）：午市 10:45–13:00，晚市 16:45–18:30，提供糖尿病餐与低脂软食，支持护工代订送餐。\n2. 康乐适老理发屋（东门便民亭）：65 岁以上老人洗剪吹 15 元，行动不便者可由社区端预约上门服务。",
        "source_org": "社区便民服务联盟",
        "event_time": "每日 10:45–18:30",
        "event_location": "社区北门长者食堂 / 东门便民亭",
        "participation": "持敬老卡享优惠，行动不便可请护工代办",
        "valid_days": 60,
        "broadcast_enabled": False,
    },
    {
        "category": "notice",
        "title": "冬季供暖与防寒降温街道温馨提示",
        "summary": "本周气温下降，请长者早晚注意保暖，室内使用取暖设备时保持适度通风，雨雪天气尽量减少独自出门。",
        "content": "街道办提示：降温期间心脑血管易受刺激，请按时服用常规药物，起床遵循“醒后躺半分钟、坐起半分钟、腿垂床沿半分钟”原则，如需代买蔬菜药品可随时呼叫社区护工。",
        "source_org": "街道办事处",
        "event_time": "近期持续有效",
        "event_location": "全社区",
        "participation": "有生活采买需要请随时呼叫社区护工",
        "valid_days": 30,
        "broadcast_enabled": False,
    },
)


def ensure_v2_seed(store) -> None:
    """Populate initial V2 knowledge articles, sample health tags, and sample schedules if empty."""
    now = time.time()
    if not store.knowledge_articles(include_archived=True):
        for item in DEFAULT_ARTICLES:
            valid_days = item.get("valid_days")
            valid_until = (now + valid_days * 86400) if valid_days else None
            store.create_article(
                category=item["category"],
                title=item["title"],
                summary=item["summary"],
                content=item["content"],
                source_org=item["source_org"],
                event_time=item.get("event_time", ""),
                event_location=item.get("event_location", ""),
                participation=item.get("participation", ""),
                valid_until=valid_until,
                broadcast_enabled=item.get("broadcast_enabled", False),
            )

    if not store.schedules(active_only=False):
        members = store.members()
        if members:
            first = members[0]
            store.create_schedule(
                scope="member", member_id=first["id"], device_id=first.get("household_id"),
                kind="medication", title="早间降压药提醒",
                spoken_text=f"{first['name']}，早上好，到时间吃早间降压药啦，请用温水送服一片。",
                time_of_day="08:30", date_rule="daily",
                dosage_note="经家属确认：氨氯地平 1 片，饭后温水送服（不可语音删改）",
                locked=True, confirmed_by="家属确认",
            )
            store.create_schedule(
                scope="member", member_id=first["id"], device_id=first.get("household_id"),
                kind="health", title="下午喝温水与起身舒展",
                spoken_text="下午好，坐久了记得喝杯温水，顺便轻轻活动一下手腕和脚踝。",
                time_of_day="15:00", date_rule="daily",
                dosage_note="每日补水 200ml，轻柔伸展防久坐僵硬",
                locked=True, confirmed_by="社区护理",
            )
            store.create_schedule(
                scope="member", member_id=first["id"], device_id=first.get("household_id"),
                kind="medication", title="晚间常规用药提醒",
                spoken_text="晚上好，记得按计划服用晚间常规药物，吃好后告诉我一声就行。",
                time_of_day="19:30", date_rule="daily",
                dosage_note="经家属确认：晚间常规用药 1 次",
                locked=True, confirmed_by="家属确认",
            )
            if not store.member_tags(first["id"]):
                store.add_member_tag(first["id"], "condition", "高血压", added_by="家属确认")
                store.add_member_tag(first["id"], "mobility", "低行动力·需慢行", added_by="社区护理")
                store.add_member_tag(first["id"], "allergy", "青霉素过敏", added_by="家属确认")
                store.add_member_tag(first["id"], "habit", "偏好慢速清晰播报", added_by="社区护理")
        # Community-wide activity & safety broadcast schedules
        store.create_schedule(
            scope="community", kind="activity", title="社区免费测血压与中医义诊",
            spoken_text="温馨提醒：社区一楼活动室上午九点有免费测血压和中医义诊，需要护工陪同可以随时告诉我。",
            time_of_day="08:45", date_rule="wed",
            dosage_note="社区一楼综合活动室", locked=False, confirmed_by="挪德卡莱居委会",
        )
        store.create_schedule(
            scope="community", kind="safety", title="每周居家安全与防诈骗播报",
            spoken_text="安全小提醒：凡是电话里自称公检法要求转账或索要验证码的都是诈骗，遇到疑问随时叫社区护工核实。",
            time_of_day="10:30", date_rule="mon,thu",
            dosage_note="来源：公安反诈宣传中心", locked=False, confirmed_by="社区安全站",
        )
