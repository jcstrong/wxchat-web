# -*- coding: utf-8 -*-
"""演示数据：生成一套结构与真实微信库一致的虚构数据。

不需要任何配置和密钥就能体验完整流程（python3 server.py --demo），
也让开发、截图、自动化测试不必接触真实聊天记录。里面的人名和内容全部是编的。
"""
import datetime
import hashlib
import os
import random
import sqlite3
import struct
import time
import zlib

from .decoder import type_value as TV
from .util import table_name, wipe_dir

ME = "wxid_demo_me"

# username, 昵称, 备注, 微信号, 是否好友, 头像颜色
PEOPLE = [
    ("wxid_zhang001", "三水", "张三", "zhangsan_88", 1, (79, 124, 240)),
    ("wxid_liming01", "小李", "小李（李明）", "liming", 1, (14, 165, 164)),
    ("wxid_lina02", "小李", "小李（李娜）", "lina_li", 1, (219, 39, 119)),
    ("wxid_lixl03", "小李同学", "", "xiaoli_student", 1, (139, 92, 246)),
    ("wxid_wangwu04", "王五", "", "wangwu2020", 1, (217, 119, 6)),
    ("wxid_lily05", "Lily", "Lily", "lily_flower", 1, (225, 29, 72)),
    ("wxid_chen06", "陈晨", "", "", 0, (79, 124, 240)),
    ("wxid_liu07", "刘洋", "", "", 0, (219, 39, 119)),
    ("88888888@chatroom", "产品讨论组", "", "", 0, (124, 58, 237)),
    ("gh_techdaily", "科技早知道", "", "", 0, (8, 145, 178)),
]
ZH, LM, LN, LX, WW, LL, CHEN, LIU, GROUP, GH = [p[0] for p in PEOPLE]

MSG_SCHEMA = (
    'CREATE TABLE "%s" ('
    "local_id INTEGER PRIMARY KEY, server_id INTEGER, local_type INTEGER, sort_seq INTEGER, "
    "real_sender_id INTEGER, create_time INTEGER, status INTEGER, upload_status INTEGER, "
    "download_status INTEGER, server_seq INTEGER, origin_source INTEGER, source TEXT, "
    "message_content TEXT, compress_content TEXT, packed_info_data BLOB, "
    "WCDB_CT_message_content INTEGER, WCDB_CT_source INTEGER)"
)


def T(s):
    fmt = "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
    return int(time.mktime(time.strptime(s, fmt)))


def file_xml(name, size, ext):
    return ("<msg><appmsg><title>%s</title><type>6</type><appattach><totallen>%d</totallen>"
            "<fileext>%s</fileext></appattach></appmsg></msg>" % (name, size, ext))


def link_xml(title, url, source="网页"):
    return ('<msg><appmsg><title>%s</title><des>示例说明</des><type>5</type><url>%s</url>'
            "<sourcedisplayname>%s</sourcedisplayname></appmsg></msg>" % (title, url, source))


def _png(rgb, size=96):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    row = b"\x00" + bytes(rgb) * size
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * size, 9)) + chunk(b"IEND", b""))


def _sample_png(c1, c2, c3, width=320, height=200):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    rows = []
    for y in range(height):
        if y < height // 3:
            rgb = c1
        elif y < (height * 2) // 3:
            rgb = c2
        else:
            rgb = c3
        line = bytearray(1 + width * 3)
        for x in range(width):
            if (x // 24 + y // 24) % 2 == 0:
                r, g, b = rgb
            else:
                r, g, b = min(255, rgb[0] + 28), min(255, rgb[1] + 28), min(255, rgb[2] + 28)
            i = 1 + x * 3
            line[i] = r
            line[i + 1] = g
            line[i + 2] = b
        rows.append(bytes(line))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


DEMO_IMAGES = (
    (ZH, "2026-09", "a1b2c3d4e5f60718293a4b5c6d7e8f01", ((59, 130, 246), (14, 165, 164), (241, 245, 249))),
    (LL, "2026-12", "b2c3d4e5f60718293a4b5c6d7e8f0102", ((236, 72, 153), (139, 92, 246), (253, 242, 248))),
    (GROUP, "2026-12", "c3d4e5f60718293a4b5c6d7e8f010203", ((16, 185, 129), (245, 158, 11), (236, 253, 245))),
)


def _lines(target, rows):
    """把 (时间, 发送者, 文字) 追加为 [ts, sender, 类型, 内容]，调用方在前面补上会话。"""
    for ts, who, text in rows:
        target.append([T(ts), who, 1, text])


def _collect():
    m = []

    # ---- 张三：加好友 + 一段固定的对话 + 长期往来的填充消息 ----
    z = []
    _lines(z, [
        ("2024-03-18 21:07", ZH, "你好，我是张三，老周推荐来找你的"),
        ("2024-03-18 21:10", ME, "你好你好"),
        ("2026-09-10 09:12", ZH, "早，方案我看完了，整体没问题"),
        ("2026-09-10 09:13", ME, "那第三节的预算要不要再压一压？"),
        ("2026-09-10 09:15", ZH, "可以，差旅那块按上次的口径走就行"),
        ("2026-09-10 09:21", ME, "收到，我下午改完发你"),
        ("2026-09-10 14:03", ZH, "这张图里的数据是哪天的？"),
        ("2026-09-10 14:05", ME, "上周五的，我再把原始表发你"),
        ("2026-09-10 18:31", ME, "好的，明天当面聊"),
        ("2026-09-11 08:50", ZH, "在吗，今天几点方便？"),
        ("2026-09-11 08:52", ME, "十点半以后都可以"),
    ])
    m += [[ZH] + row for row in z]
    m += [
        [ZH, T("2024-03-18 21:09"), "", 10000, "你已添加了张三，现在可以开始聊天了"],
        [ZH, T("2026-09-10 09:15"), ZH, TV(49, 6), file_xml("Q4预算表.xlsx", 241664, "xlsx")],
        [ZH, T("2026-09-10 14:02"), ME, 3, '<msg><img md5="a1b2c3d4e5f60718293a4b5c6d7e8f01" length="102400"/></msg>'],
        [ZH, T("2026-09-10 18:30"), ZH, 34, '<msg><voicemsg voicelength="12000"/></msg>'],
        [ZH, T("2026-09-11 08:52"), ZH, TV(49, 5), link_xml("Q4 排期说明", "https://docs.example.com/q4-plan", "团队文档")],
        [ZH, T("2026-09-11 16:10"), ME, 10002, '<sysmsg type="revokemsg"><revokemsg><newmsginfo><![CDATA["我" 撤回了一条消息]]></newmsginfo></revokemsg></sysmsg>'],
        [ZH, T("2026-02-17 09:00"), ZH, TV(49, 57), "<msg><appmsg><title>微信红包</title><type>57</type><wcpayinfo><paysubtype>1</paysubtype></wcpayinfo></appmsg></msg>"],
        [ZH, T("2026-02-17 09:03"), ME, 1, "新年快乐！"],
        [ZH, T("2026-03-03 10:00"), ZH, 47, '<msg><emoji md5="demo" len="840"/></msg>'],
        [ZH, T("2026-04-21 18:00"), ZH, 43, '<msg><videomsg length="24576000" playlength="75"/></msg>'],
        [ZH, T("2026-05-06 16:20"), ZH, TV(49, 2000), "<msg><appmsg><title>微信转账</title><type>2000</type><wcpayinfo><pay_memo>上次垫付的餐费</pay_memo></wcpayinfo></appmsg></msg>"],
        [ZH, T("2026-05-20 14:00"), ZH, TV(49, 19), '<msg><appmsg><title>聊天记录</title><type>19</type><recordinfo><datalist count="5"><dataitem datatype="1" dataid="1"/></datalist></recordinfo></appmsg></msg>'],
        [ZH, T("2026-06-18 12:00"), ME, TV(1, 57), '<msg><appmsg><title>周五可以，下午三点</title><type>57</type><refermsg><type>1</type><displayname>张三</displayname><content>这周哪天有空碰一下？</content></refermsg></appmsg></msg>'],
        [ZH, T("2026-07-12 11:30"), ZH, 48, '<msg><location x="30.657" y="104.066" label="天府广场" poiname="天府广场" poiaddr="人民中路"/></msg>'],
        [ZH, T("2026-08-03 20:00"), ME, 50, '<voipmsg type="0" dur="312000"/>'],
        [ZH, T("2026-11-11 12:00"), ZH, TV(49, 36), '<msg><appmsg><title>点餐小程序</title><type>36</type><url>https://example.com/mp</url><sourcedisplayname>小程序</sourcedisplayname></appmsg></msg>'],
    ]
    rnd = random.Random(20261207)
    pool_them = ["这周有空碰一下吗？", "那个文档我看完了，有两点想聊聊", "预算那边财务说还要补个说明", "周会的材料你先发我一份",
                 "今天先这样，明天继续", "收到，辛苦了", "客户那边反馈不错", "下个月的排期出了吗？", "发票抬头发我一下", "周五前给到可以吗？"]
    pool_me = ["可以，周三下午如何？", "好，我整理一下发你", "没问题，今晚给你", "收到", "稍等，我看一下日历",
               "这个口径需要再确认一下", "已发你邮箱，注意查收", "行，那先这么定"]
    day = datetime.datetime(2024, 3, 25, 10, 0)
    end = T("2026-12-05 23:59")
    while True:
        ts = int(time.mktime(day.timetuple()) + rnd.randint(-3 * 3600, 8 * 3600))
        if ts >= end:
            break
        if not T("2026-09-10 00:00") <= ts <= T("2026-09-12 00:00"):
            for k in range(rnd.randint(2, 4)):
                sender = ZH if k % 2 == 0 else ME
                m.append([ZH, ts + k * rnd.randint(40, 900), sender, 1, rnd.choice(pool_them if sender == ZH else pool_me)])
        day += datetime.timedelta(days=rnd.randint(4, 9))

    # ---- 其他会话 ----
    w = []
    _lines(w, [
        ("2026-11-20 19:02", WW, "成都那家新开的火锅你去了没？"), ("2026-11-20 19:05", ME, "哪家？春熙路那个？"),
        ("2026-11-20 19:06", WW, "对，蜀大侠，晚上排队要一小时"), ("2026-11-20 19:08", WW, "建议下午五点半去，不用等"),
        ("2026-11-20 19:10", ME, "收到，周五去试试"), ("2026-11-23 12:40", ME, "去了，确实不错，毛肚很脆"),
        ("2026-11-23 12:45", WW, "哈哈，下次带上李四"), ("2026-12-01 21:15", WW, "这周末去龙泉山看日出不？"),
        ("2026-12-01 21:20", ME, "可以，几点出发？"), ("2026-12-01 21:22", WW, "凌晨四点半，我开车"),
    ])
    m += [[WW] + row for row in w]

    l = []
    _lines(l, [
        ("2026-12-05 10:12", LL, "周末的展览还去吗？"), ("2026-12-05 10:15", ME, "去，周六上午如何？"),
        ("2026-12-05 10:16", LL, "See you at the museum then!"), ("2026-12-05 10:18", ME, "See you tomorrow!"),
    ])
    m += [[LL] + row for row in l]
    m.append([LL, T("2026-12-04 20:30"), LL, 3, '<msg><img md5="b2c3d4e5f60718293a4b5c6d7e8f0102" length="204800"/></msg>'])

    m.append([LM, T("2026-12-03 14:22"), LM, TV(49, 6), file_xml("Q3复盘.pdf", 1887436, "pdf")])
    m.append([LM, T("2026-12-03 14:23"), ME, 1, "收到，我看一下"])
    m.append([LM, T("2026-12-04 09:10"), LM, TV(49, 6), file_xml("需求清单_v2.xlsx", 241664, "xlsx")])
    m.append([LM, T("2026-12-05 20:15"), LM, TV(49, 6), file_xml("设计稿_1210.zip", 19398656, "zip")])
    m.append([LM, T("2026-12-06 11:02"), LM, TV(49, 6), file_xml("评审会议纪要.docx", 90112, "docx")])
    m.append([LM, T("2026-12-06 11:03"), LM, 1, "麻烦今天内给个反馈"])

    n = []
    _lines(n, [
        ("2026-10-18 09:30", LN, "周末去爬山吗？"), ("2026-10-18 09:35", ME, "去哪座？"), ("2026-10-18 09:36", LN, "青城山，前山"),
        ("2026-10-18 09:40", ME, "好啊，几点？"), ("2026-10-18 09:41", LN, "早上七点地铁口见"),
    ])
    m += [[LN] + row for row in n]

    x = []
    _lines(x, [("2025-05-12 20:10", LX, "老师，这次作业交到哪里？"), ("2025-05-12 20:15", ME, "发我邮箱就行"), ("2025-05-12 20:16", LX, "好的谢谢老师")])
    m += [[LX] + row for row in x]

    g = []
    _lines(g, [
        ("2026-12-04 10:02", CHEN, "下午三点的评审别忘了，会议室订了 B 栋 403"),
        ("2026-12-04 10:05", LIU, "我可能晚十分钟，先开始不用等我"),
        ("2026-12-04 10:06", ME, "收到，demo 我中午前发群里"),
        ("2026-12-04 12:45", CHEN, "看了，第三步的跳转有点绕，评审时重点过一下"),
        ("2026-12-04 16:20", CHEN, "结论：本周修跳转，下周一灰度 5%"),
        ("2026-12-04 16:21", ME, "OK，我排一下"),
        ("2026-12-05 09:30", LIU, "灰度的监控指标我加一下"),
        ("2026-12-05 09:40", CHEN, "好，昨天评审的纪要我整理好了，晚点发出来"),
    ])
    m += [[GROUP] + row for row in g]
    m.append([GROUP, T("2026-12-04 12:41"), ME, 43, '<msg><videomsg length="50331648" playlength="140"/></msg>'])
    m.append([GROUP, T("2026-12-04 15:58"), LIU, 3, '<msg><img md5="c3d4e5f60718293a4b5c6d7e8f010203" length="307200"/></msg>'])

    c = []
    _lines(c, [("2026-12-04 15:30", CHEN, "会议室投影仪有点问题，我找人看了"), ("2026-12-04 15:32", ME, "好，谢谢")])
    m += [[CHEN] + row for row in c]

    for ts, title in (("2026-12-06 08:00", "本周最值得关注的 10 款 AI 产品"), ("2026-12-03 08:00", "端侧大模型这一年"), ("2026-11-28 08:00", "手机影像技术的下一个十年")):
        m.append([GH, T(ts), GH, TV(49, 5), link_xml(title, "https://example.com/news", "公众号")])
    return m


def _connect(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    os.chmod(path, 0o600)
    return conn


def _write_messages(path, items):
    conn = _connect(path)
    try:
        conn.executescript(
            "CREATE TABLE Name2Id (user_name TEXT, is_session INTEGER);"
            "CREATE TABLE TimeStamp (timestamp INTEGER);"
            "CREATE TABLE wcdb_builtin_compression_record (tableName TEXT, columns TEXT, rowid INTEGER);"
        )
        conn.execute("INSERT INTO TimeStamp VALUES (?)", (items[0][1] if items else 0,))
        ids = {}
        per = {}
        for conv, ts, sender, local_type, content in items:
            for u in (conv, sender):
                if u and u not in ids:
                    cur = conn.execute("INSERT INTO Name2Id(user_name, is_session) VALUES (?, ?)", (u, 1 if u == conv else 0))
                    ids[u] = cur.lastrowid
            per.setdefault(conv, []).append((ts, ids.get(sender, 0), local_type, content))
        for conv, rows in per.items():
            conn.execute(MSG_SCHEMA % table_name(conv))
            conn.executemany(
                'INSERT INTO "%s" (local_id, local_type, real_sender_id, create_time, message_content, WCDB_CT_message_content) VALUES (?, ?, ?, ?, ?, 0)' % table_name(conv),
                [(i + 1, local_type, sid, ts, content) for i, (ts, sid, local_type, content) in enumerate(rows)],
            )
        conn.commit()
    finally:
        conn.close()


def build(root):
    """在 root 下生成整套库，返回 {shards: 新→旧, tables: {分片: {消息表名}}}。"""
    wipe_dir(root)
    msgs = _collect()
    split = T("2026-01-01 00:00")
    groups = [("message/message_0.db", [m for m in msgs if m[1] >= split]), ("message/message_1.db", [m for m in msgs if m[1] < split])]
    tables = {}
    for rel, items in groups:
        items.sort(key=lambda m: (m[0], m[1]))
        _write_messages(os.path.join(root, rel), items)
        tables[rel] = {table_name(m[0]) for m in items}

    conn = _connect(os.path.join(root, "contact", "contact.db"))
    try:
        conn.execute("CREATE TABLE contact (id INTEGER PRIMARY KEY, username TEXT, local_type INTEGER, alias TEXT, nick_name TEXT, remark TEXT, delete_flag INTEGER)")
        conn.executemany("INSERT INTO contact(username, local_type, alias, nick_name, remark, delete_flag) VALUES (?, ?, ?, ?, ?, 0)",
                         [(p[0], p[4], p[3], p[1], p[2]) for p in PEOPLE])
        conn.commit()
    finally:
        conn.close()

    last = {}
    for conv, ts, sender, local_type, content in msgs:
        if conv not in last or ts > last[conv][0]:
            last[conv] = (ts, sender, local_type, content)
    name_of = {p[0]: (p[2] or p[1]) for p in PEOPLE}
    conn = _connect(os.path.join(root, "session", "session.db"))
    try:
        conn.execute("CREATE TABLE SessionTable (username TEXT, type INTEGER, summary TEXT, last_timestamp INTEGER, sort_timestamp INTEGER, unread_count INTEGER, is_hidden INTEGER)")
        for conv, (ts, sender, local_type, content) in last.items():
            if local_type == 1:
                summary = content
            elif local_type in (3, 34, 43, 47):
                summary = "[图片]" if local_type == 3 else ("[语音]" if local_type == 34 else ("[视频]" if local_type == 43 else "[表情]"))
            else:
                summary = "[文件或链接]"
            if conv.endswith("@chatroom") and sender in name_of:
                summary = "%s: %s" % (name_of[sender], summary)
            conn.execute("INSERT INTO SessionTable VALUES (?, 0, ?, ?, ?, ?, 0)", (conv, summary, ts, ts, 0))
        conn.commit()
    finally:
        conn.close()

    conn = _connect(os.path.join(root, "head_image", "head_image.db"))
    try:
        conn.execute("CREATE TABLE head_image (username TEXT, md5 TEXT, image_buffer BLOB, update_time INTEGER)")
        conn.executemany("INSERT INTO head_image VALUES (?, ?, ?, ?)", [(p[0], "demo", _png(p[5]), 0) for p in PEOPLE] + [(ME, "demo", _png((7, 193, 96)), 0)])
        conn.commit()
    finally:
        conn.close()
    for conv, month, md5, colors in DEMO_IMAGES:
        img_dir = os.path.join(root, "msg", "attach", hashlib.md5(conv.encode("utf-8")).hexdigest(), month, "Img")
        os.makedirs(img_dir, exist_ok=True)
        full_png = _sample_png(*colors, width=320, height=200)
        thumb_png = _sample_png(*colors, width=160, height=100)
        for name, data in ((md5 + ".dat", full_png), (md5 + "_t.dat", thumb_png)):
            fp = os.path.join(img_dir, name)
            with open(fp, "wb") as f:
                f.write(data)
            os.chmod(fp, 0o600)
    return {"shards": [rel for rel, _ in groups], "tables": tables}
