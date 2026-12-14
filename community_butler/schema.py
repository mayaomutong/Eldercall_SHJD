from __future__ import annotations


TABLES = (
    ("root", "communities", "社区", "共享目录中的社区标识。默认社区使用主库，其余社区各有独立库。"),
    ("root", "role_access", "护理与角色", "护理与社区端授权。community 对应 communities.id。"),
    ("root", "care_profiles", "护理档案", "通过 role_id 对应护理人员，记录值班安排与服务方向。"),
    ("community", "devices", "家庭端", "当前一条设备登记作为一个家庭端节点，记录名称、地点和连接时间。"),
    ("community", "household_members", "家庭居民", "一户可关联多位老人。每位居民可选择一个归属家庭端。"),
    ("community", "members", "居民档案", "称呼、文字档案及修订版本。归属由 household_members 维护。"),
    ("community", "memories", "居民记忆", "原文、来源、时间、类型和核实状态。没有 member_id 的记录进入待归属。"),
    ("community", "care_cases", "护理呼叫", "关联家庭端。assignee 在共享库中对应 role_access.id。"),
    ("community", "care_messages", "呼叫消息", "按呼叫保留家庭、社区和护理消息。"),
    ("community", "sessions", "设备会话", "通过 device_id 标识发起会话的家庭端。"),
    ("community", "turns", "语音轮次", "保存语音处理的状态及会话标识。"),
    ("community", "voices", "声纹登记", "居民与声纹样本的关联。这里只显示表结构。"),
)


def inspect_tables(root, store):
    tables = []
    for scope, key, name, description in TABLES:
        source = root if scope == "root" else store
        with source.db() as db:
            columns = [dict(row) for row in db.execute(f"PRAGMA table_info({key})")]
            relations = {row["from"]: f"{row['table']}.{row['to']}" for row in db.execute(f"PRAGMA foreign_key_list({key})")}
            count = db.execute(f"SELECT COUNT(*) FROM {key}").fetchone()[0]
        tables.append({"table": key, "title": name, "description": description, "scope": scope,
                       "count": count, "columns": columns, "relations": relations})
    return tables
