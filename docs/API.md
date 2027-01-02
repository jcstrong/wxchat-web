# 接口说明

本文档描述网页前端和 AI agent 用到的全部 HTTP 接口。以代码为准（`wxweb/httpd.py`），发现不一致请提 issue。

所有接口都在 `/api/` 下，请求和响应都是 JSON（UTF-8），除了头像和 agent 协议说明。

## 约定

**请求头**

- `POST` / `PUT` / `DELETE` 必须带 `X-Requested-With: fetch`（或 `xmlhttprequest`），否则返回 403 `forbidden`。这是为了防止别的网页借用户的登录状态发请求。
- `Host` 必须是 IP、`localhost`，或设置里 `allowed_hosts` 中的主机名，否则返回 400 `bad_host`（防止恶意网页冒充本机地址）。

**权限分三类**

| 类型 | 凭证 | 说明 |
|---|---|---|
| 公开 | 无 | 状态查询、首次设置、登录 |
| 用户 | Cookie `wxweb_session` | 网页登录后使用 |
| agent | `Authorization: Bearer <令牌>` | 长期令牌或一次性令牌 |

**错误格式**

```json
{"error": {"code": "bad_password", "message": "密码不对"}}
```

常见的 `code`：`unauthorized`（未登录或令牌无效）、`forbidden`（缺少请求头）、`not_found`、`bad_request`、`too_large`（请求体超过 1 MiB）、`busy`、`locked`（登录尝试过多）、`bad_setup_code`、`bad_host`、`bad_listen_host`、`bad_port`、`already_setup`、`not_setup`、`remote_disabled`，以及数据源相关的 `not_configured`、`data_dir`、`key_file`、`bad_key`、`missing_db`、`no_shard`、`index_failed`、`copy_corrupt`、`io`。带 `Retry-After` 语义的那几个（`not_ready`、`index_failed`、`busy`、`copy_corrupt`、`io`）返回 503，可以稍后重试（`io` 是暂时打不开数据库副本）。登录请求排队过多时也返回 `busy`，但状态码是 429。

**时间**：`ts` 是 Unix 秒；`time` 是 `YYYY-MM-DD HH:MM:SS`，按服务端所在时区。

---

## 公开接口

### `GET /api/status`

```json
{"version": "0.1.0", "demo": false, "setup": true, "setup_code_required": false,
 "supervised": true, "agent_mode": "off", "authenticated": true, "port": 8797}
```

`setup_code_required`：还没完成首次设置、且需要设置码时为 `true`。`supervised`：由 launchd 等托管运行（退出后会自动重启）时为 `true`。`port` 是这次实际监听的端口（首次设置向导里端口一栏的默认值）。

### `POST /api/setup/detect`

在本机的常见位置找微信数据目录和密钥文件，并检测 Tailscale。未完成设置时必须带设置码。

请求：`{"setup_code": "…"}`（已完成设置后不需要）

```json
{"data_dirs": ["/Users/…/xwechat_files/wxid_xxx"], "key_files": ["/Users/…/.wxchat-web/wechat-passphrase.json"],
 "tailscale": {"ip": "100.x.x.x", "host": "your-mac.xxxxx.ts.net"}}
```

### `POST /api/setup`

首次设置。设置码、数据目录和密钥文件都验证通过后才写入。

请求：

```json
{"setup_code": "…", "data_dir": "/…/xwechat_files/wxid_xxx", "key_file": "/…/wechat-passphrase.json",
 "password": "至少 8 位", "listen_host": "127.0.0.1", "port": 8797, "my_username": ""}
```

- `data_dir`：微信 4.x 的账号目录（其下有 `db_storage`），也可以直接指到 `db_storage`。
- `key_file`：`wechat-passphrase.json`，或内容是 64 位十六进制的文本文件。
- `listen_host`：`127.0.0.1`（仅本机）、某个网卡的 IPv4 地址（例如 Tailscale 的地址）或 `0.0.0.0`（局域网）。只接受 IPv4 地址，别的写法返回 400 `bad_listen_host`。
- `my_username`：可留空，按账号目录名推断。

响应：`{"ok": true, "restart_required": false}`，同时下发登录 Cookie。

`restart_required` 为 `true` 表示监听地址或端口变了：托管运行时服务会自动重启；手动运行时需要重新启动一次。

### `POST /api/auth/login`

请求：`{"password": "…"}` → `{"ok": true}` 并下发 Cookie。密码不对返回 401 `bad_password`；连续失败会逐步加长等待，超过上限返回 429 `locked`；排队的登录请求太多时返回 429 `busy`。

### `POST /api/auth/logout`

不需要请求体（仍要带 `X-Requested-With` 请求头）→ `{"ok": true}` 并清除 Cookie，当前登录立即失效。

### `GET /api/me`

确认登录还有效：`{"authenticated": true, "demo": false}`；没登录返回 401 `unauthorized`。`demo` 表示当前是不是演示模式。

---

## 用户接口

### 会话与消息

#### `GET /api/conversations?q=&limit=&offset=`

会话列表，按最近消息排序。`q` 按名字、备注、微信号过滤。

```json
{"items": [{"username": "wxid_xxx", "name": "显示名", "remark": "", "nickname": "", "alias": "",
            "is_me": false, "is_group": false, "kind": "friend", "last_ts": 1796000000,
            "last_time": "2026-12-05 20:15:00", "summary": "最后一条消息的摘要"}],
 "total": 9, "offset": 0}
```

`kind`：`friend`、`group`、`official` 等。`username` 是微信内部 ID（群聊形如 `xxxxx@chatroom`），下面各接口都用它。

#### `GET /api/conversations/{username}`

联系人信息，加统计：`stats: {count, first_ts, first_time, last_ts, last_time, years: {"2024": 121}}`，以及服务端当前时间 `now: {ts, time}`。

#### `GET /api/messages`

取一页消息，按时间正序。

| 参数 | 说明 |
|---|---|
| `username` | 必填 |
| `limit` | 每页条数，默认 50，最大 200 |
| `direction` | `latest`（最新一页，默认）、`older`（比 `cursor` 更早）、`newer`（比 `cursor` 更新） |
| `cursor` | `分片序号:消息编号`，取自上一页响应 |
| `around_ts` | 不带 `cursor` 时：从这个时间的第一条消息开始往后取（用于“跳到某天”） |
| `from_ts` / `until_ts` | 只取 `[from_ts, until_ts)` 范围内的消息，翻页时同样生效 |
| `types` | 逗号分隔的类型，如 `file,image` |
| `q` | 关键词，只取包含它的消息 |

```json
{"contact": {"username": "wxid_xxx", "name": "…", "is_group": false},
 "messages": [{"id": "message/message_0.db:117", "ts": 1788061902, "time": "2026-08-30 11:51:42",
               "date": "2026-08-30", "sender": "张三", "sender_username": "wxid_xxx", "me": false,
               "type": "text", "text": "…", "title": "", "file": null, "link": null,
               "duration": null, "quote": null}],
 "older": {"cursor": "0:117", "has_more": true},
 "newer": {"cursor": "0:166", "has_more": false}}
```

翻页规则：`older.cursor` / `newer.cursor` 是本页最早 / 最新一条消息的位置；带 `from_ts`/`until_ts` 时，`has_more` 只在范围之内计算。想越过范围继续往前或往后翻，去掉这两个参数、只带 `cursor` 和 `direction` 即可（网页上“加载更早 / 后续的消息”就是这样做的）。

消息类型（`type`）：`text`、`image`、`video`、`voice`、`file`、`link`、`sticker`、`quote`、`system`、`card`、`location`、`call`、`redpacket`、`transfer`、`miniprogram`、`forward`、`channels`、`music`、`other`。

- `file`：`file: {name, size, ext}`
- `link`：`link: {title, url, source, desc}`
- `image`：`image: {url, thumb}`（指向 `GET /api/image`）
- `voice` / `video` / `call`：`duration`（秒）
- `quote`：`quote: {name, text}`（被引用的人和内容）
- 没装可选依赖 `zstandard` 时，图片、文件、链接等消息只能显示成占位文字。

#### `GET /api/messages/search?username=&q=&limit=`

在某个会话里搜关键词，返回 `{"messages": [...], "limit": 50}`。

#### `GET /api/search?q=&limit=`

在所有会话里搜关键词。返回的消息多带一个 `conversation: {username, name, is_group}`。

#### `GET /api/files?username=&kinds=file&limit=`

文件、图片、视频等列表。`kinds` 逗号分隔（`file`、`image`、`video` 等），不带 `username` 时查所有会话。

#### `GET /api/contacts?q=&limit=`

按名字、备注、微信号找联系人。

#### `GET /api/avatar/{username}`

头像图片（JPEG / PNG / GIF / WebP）。没有头像返回 404。支持 `ETag` / `If-None-Match`，返回 304 表示没变。

#### `GET /api/image?username=&id=&thumb=&refresh=`

聊天图片（JPEG / PNG / GIF / WebP / BMP）。

| 参数 | 说明 |
|---|---|
| `username` | 必填，会话的微信内部 ID |
| `id` | 必填，消息的 `id`（形如 `message/message_0.db:117`） |
| `thumb` | 可选，`1` 或 `true` 时优先返回缩略图 |
| `refresh` | 可选，`1` 或 `true` 时跳过服务端图片缓存重新查找解密 |

自动定位并解密本地图片（支持明文、旧版 XOR、微信 4.x V1/V2 `.dat` 以及 `hardlink.db` 映射）。请求非缩略图时，会严格按 `_h.dat`（原图） → `.dat` 等高清文件 → `_t.dat`（缩略图）顺序跨引用与 `hardlink.db` 查找，并在首个候选解密失败时自动尝试下一个。

响应头 `X-Image-Quality` 标明实际返回的清晰度：`hd`、`full` 或 `thumb`。当非缩略图请求回退到缩略图（本地尚未下载高清图）时，服务不缓存并下发 `Cache-Control: no-store`；高清图下发 `Cache-Control: private, no-cache` 并支持 `ETag` / `If-None-Match`（304）。找不到或无法解密返回 404，缺少参数返回 400。

### 问答

#### `POST /api/queries`

提问。请求：`{"text": "问题", "context": {"username": "wxid_xxx", "parent": "上一条的 id"}}`（`context` 可省略）。

响应 202，是一条记录：

```json
{"id": "1a2b3c4d5e6f7a8b", "text": "问题", "status": "working", "created_at": 1796640000,
 "done_at": null, "type": null, "by": null, "context": {}}
```

#### `GET /api/queries/{id}`

查结果。`status` 为 `working` 或 `done`。带 `wait=<秒>`（最大 60）时长轮询，最多等到处理完或超时。

`done` 时带 `result`，`type` 是下面几种之一：

| `type` | 含义 | 主要字段 |
|---|---|---|
| `answer` | 一句话结论 | `main`、`sub`、`facts: [[名称, 值]]`、`first`（相关的最早几条消息）、`thread` |
| `messages` | 一段聊天记录 | `contact`、`title`、`range`、`summary`、`messages`、`older`、`newer`、`thread` |
| `files` | 文件列表 | `contact`、`title`、`scope`、`files`、`thread` |
| `choice` | 联系人有重名，需要选 | `title`、`options: [{id, label, sub}]` |
| `empty` | 没有结果 | `title`、`detail`、`acts: [[按钮文字, 要提问的话]]` |
| `need_agent` | 不接 agent 答不了 | `title`、`detail`、`acts` |
| `error` | 出错 | `title`、`detail`、`code` |

`thread` 描述这个结果对应哪段聊天记录：`{username, around_ts, from_ts, until_ts, types, q, limit}`。`by` 是 `builtin`（内置问答）、`openclaw`、`hermes` 或 `poll`（agent）。

#### `GET /api/queries/{id}/messages?cursor=&direction=&limit=`

在问答结果里翻页，参数和返回同 `/api/messages`，并沿用该结果的范围、类型和关键词条件。

不带 `cursor` 时，用这个结果自己那一侧的游标（结果里最早 / 最新一条消息的位置）；结果本身没有游标（一句话答案那种）时，按它的起点取一页。想越过原问题的时间范围继续往前或往后，去掉范围、只带 `cursor` 和 `direction` 去调 `/api/messages`。

#### `POST /api/queries/{id}/choose`

请求：`{"id": "选项的 id"}`。带着选择重新提问，响应 202，是一条新的记录（`context.parent` 指向原来那条）。

#### `GET /api/queries?limit=`

问答历史，新的在前。每条只有摘要（`summary`），完整结果用 `GET /api/queries/{id}` 取。

#### `POST /api/queries/clear`、`DELETE /api/queries/{id}`

清空历史、删除一条。

### 设置

#### `GET /api/settings`

```json
{"settings": {"data_dir": "…", "key_file": "…", "listen_host": "127.0.0.1", "port": 8797,
              "agent": {"mode": "off", "remote": false}, "cache_idle_minutes": 30,
              "my_username": "", "allowed_hosts": ["nas.local"], "configured": true},
 "agent_token": "…", "defaults": {"port": 8797}}
```

`agent_token` 是长期令牌，只在这条接口里返回。

#### `PUT /api/settings`

所有字段都可省略，只改传了的：`data_dir`、`key_file`、`my_username`、`cache_idle_minutes`、`listen_host`、`port`、`allowed_hosts`（数组）、`agent_remote`（布尔）。

先校验再保存：任何一项不合法（端口、监听地址、允许的主机名、数据目录或密钥），其他项都不会被改。响应 `{"ok": true, "restart_required": false}`。

#### `POST /api/settings/password`

请求：`{"old_password": "…", "new_password": "至少 8 位"}`。修改后其他设备上的登录会失效。

#### `POST /api/settings/detect`

同 `POST /api/setup/detect`，不需要设置码。

#### `GET /api/engine/status`、`POST /api/engine/reload`

数据源状态：`{"version": "…", "demo": false, "setup": true, "agent_mode": "off", "supervised": false,
"engine": {"engine": "real", "configured": true, "index": {"ready": true, "building": false, "done": 29, "total": 29},
           "shards": 29, "cache_files": 12, "cache_bytes": 123456789, "my_username": "…"},
"error": null}`

`error` 不为空说明数据目录或密钥有问题。`POST /api/engine/reload` 重新加载数据源。

### AI agent 接入

#### `GET /api/settings/agent`

```json
{"mode": "off", "session_key": "wxchat-web", "protocol": "（给 agent 看的协议说明全文）",
 "agent_id": "", "thinking": "low", "timeout": 600, "remote": false,
 "poll": {"url": "http://127.0.0.1:8797/api/agent/next", "token": "长期令牌"},
 "openclaw": {"ok": true, "cli": "/…/openclaw", "agents": ["a", "b"], "agent_id": "a"},
 "hermes": {"ok": true, "cli": "/…/hermes", "agents": ["default", "wxchat"], "agent_id": "default"}}
```

没找到 OpenClaw 时 `openclaw` 是 `{"ok": false, "error": "no_cli", "message": "…"}`；没找到 Hermes 时 `hermes` 同理。`hermes.agents` 是 `hermes profile list` 里的 profile 名。两边的检测结果都缓存 60 秒。

#### `POST /api/settings/agent/connect`

`mode`：

- `"openclaw"`：自动接入 OpenClaw 的 agent。可选 `agent_id`（必须在可用列表里）、`thinking`（`off` / `minimal` / `low` / `medium` / `high`）、`timeout`（30–3600 秒）。接入时会让 agent 回一句话确认连通，响应：

  ```json
  {"ok": true, "mode": "openclaw", "agent_id": "…", "agents": ["…"], "reply": "agent 的回应", "error": "", "hint": ""}
  ```

  `ok` 为 `false` 表示设置已保存，但没能确认 agent 可用，原因在 `error` 和 `hint`。
- `"hermes"`：自动接入 Hermes，`agent_id` 是 profile 名（必须在 `hermes profile list` 读出来的列表里；不传就沿用设置里存着的，再没有就用 `default` 或列表第一个）。`thinking` 映射成 `--reasoning`，`timeout` 同上。每次提问跑一次 `hermes -p <profile> chat --query-file <提示词文件> --oneshot -Q --format text --ignore-rules --toolsets terminal --max-turns 30 --run-budget <timeout> --yolo`，响应结构和 `"openclaw"` 一样，`mode` 为 `"hermes"`。
- `"poll"`：切换为通用轮询协议。响应 `{"ok": true, "mode": "poll"}`。

#### `POST /api/settings/agent/disconnect`

断开，`mode` 变回 `off`。

#### `POST /api/settings/agent/rotate`

重新生成长期令牌，旧令牌立即失效。响应 `{"token": "新令牌"}`。

---

## 给 agent 用的接口

默认只接受来自本机（回环地址）的请求；要让其他设备上的 agent 调用，在设置里把 `agent_remote` 打开。请求头 `Authorization: Bearer <令牌>`。

令牌有两种：设置里的长期令牌；或者从 `GET /api/agent/next` 领到问题时随响应下发的一次性令牌（15 分钟内有效，只能调用下面的查询工具）。

### `GET /api/agent/protocol`

协议说明全文（`text/plain`）：工具用法、结果格式、注意事项。给 agent 之前先读这个。

### `GET /api/agent/next?wait=`

轮询模式的 agent 用来领问题。`wait` 是最长等待秒数（默认 25，最大 60）。没有待处理的问题返回 204；有则返回问题记录，并多两个字段：

```json
{"id": "…", "text": "问题", "token": "一次性令牌", "prompt": "（可以直接交给模型的完整提示词）", "status": "working", "…": "…"}
```

### `POST /api/agent/answer`

请求：`{"id": "问题 id", "result": {"type": "answer", "main": "结论", "…": "…"}}`。`result` 的格式见上面“问答”一节里的 `type` 表；聊天原文、文件列表由服务按 `thread` 自己查，agent 只给结论和 `thread`。

### `GET /api/agent/tools/{name}`

查询工具，参数和返回与对应的用户接口一致：

| `name` | 对应的用户接口 |
|---|---|
| `conversations` | `GET /api/conversations` |
| `contacts` | `GET /api/contacts` |
| `conversation` | `GET /api/conversations/{username}` |
| `messages` | `GET /api/messages` |
| `search` | `GET /api/messages/search` |
| `search_all` | `GET /api/search` |
| `files` | `GET /api/files` |

这些接口都是只读的。
