# wxchat-web

用一个网页查看、搜索本机微信（Mac 版 4.x）的聊天记录，可以用一句话提问，也可以在手机上远程打开。

- **不用装依赖**：只用 Python 标准库，macOS 自带的 Python 3.9 就能跑。
- **数据留在本机**：解密和检索都在这台电脑上完成，服务默认只允许本机访问。接入 AI agent 时除外，见下文。
- **两种用法**：左边直接翻聊天记录；中间用一句话提问，比如“我和张三最早一次聊天是什么时候”。

> 本项目与腾讯无关，只用于查看自己的聊天记录。使用前请了解相关法律和微信的用户协议。

![首页：左边是聊天列表，中间用一句话提问](docs/screenshots/home.png)

![提问“最早一次聊天是什么时候”的结果](docs/screenshots/answer.png)

![直接翻看某个会话的聊天记录](docs/screenshots/chat.png)

<sub>截图来自演示模式，里面的联系人和聊天内容都是虚构的。</sub>

##它能做什么

| 功能 | 说明 |
|---|---|
| 浏览 | 会话列表、群聊发言分色显示、往前翻记录、按类型筛选、会话内搜索、跳到某一天 |
| 提问 | 不接 agent 时能答几种固定问法：最早一次聊天、某天或某段时间的记录、包含关键词的消息、发过的文件。联系人重名时会让你选 |
| 加载后续的消息 | 查完某一天的记录，可以接着往前、往后翻，不受原来那个时间范围限制 |
| AI agent | 在设置里点一下“让 agent 接入”，就能自由提问（总结、归纳、跨联系人查找）。本机装了 OpenClaw 或 Hermes 都能自动识别 |
| 远程查看 | 配合 [Tailscale](https://tailscale.com)，在手机或别的电脑上打开 |

## 快速开始

需要：macOS，Python 3.9 或更新版本，微信 4.x 在这台电脑上登录过。

**1. 启动**

```sh
git clone https://github.com/jcstrong/wxchat-web.git
cd wxchat-web
python3 server.py
```

终端里会打印类似下面的内容：

```
已启动：http://127.0.0.1:8797
设置码：XXXXXXXXXXXXXXXXXXXXXXXX
```

**2. 打开网页，完成设置**

在这台电脑的浏览器里打开 `http://127.0.0.1:8797/`，按提示填写：

- **设置码**：终端里“设置码：”后面那一串。有了它，别人就算能打开这个页面，也抢不走首次设置。
- **微信数据目录**：点“自动检测”通常就能找到，找不到就手动填（见下面“数据目录在哪”）。
- **密钥文件**：见下面“密钥文件”。
- **访问密码**：至少 8 位。

**3.（可选）装成常驻服务**

关掉终端服务就停了。想让它一直开着：

```sh
sh scripts/install_launchd.sh          # 安装并启动，之后登录就自动运行
sh scripts/install_launchd.sh --status # 看状态、访问地址，以及还没设置时的设置码
sh scripts/install_launchd.sh --uninstall
```

装成常驻服务后，日志写在运行数据目录里（`~/Library/Application Support/wxchat-web/wxchat-web.log`）。这个目录只有本人能读——首次启动的设置码会打印在日志里，不要把它挪到别的账户也能读的位置。

**4.（可选）远程查看**

在设置 →“访问方式”里把“允许从哪里打开”改成 **Tailscale**，服务会自动重启。之后装了 Tailscale 的手机、电脑在任何网络下都能打开页面。更详细的说明见 [远程访问](docs/remote-access.md)。

**先看看长什么样**

```sh
python3 server.py --demo
```

用虚构数据运行，不需要任何设置，打开 `http://127.0.0.1:8797/` 即可。演示模式只接受本机的访问。

## 数据目录在哪

微信 4.x 默认把数据放在：

```
~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<你的微信ID>/
```

这个目录下有一个 `db_storage` 文件夹。如果你在微信里改过存储位置，就填改过的那个位置。

## 密钥文件

微信的数据库是加密的，需要一把密钥才能读。你需要自己准备一个密钥文件，放在本机：

- 一个 JSON 文件，例如 `~/.wxchat-web/wechat-passphrase.json`：

  ```json
  {"passphrase": "这里是 64 位十六进制的密钥"}
  ```

  字段名也可以是 `key` 或 `passphrase_hex`。
- 或者一个文本文件，内容就是那 64 位十六进制，例如 `~/.wxchat-web/key.txt`。

这两个位置会被自动检测到。建议 `chmod 600` 这个文件。

**密钥怎么得到**：密钥要从已登录的微信进程里获取，需要用另外的工具。本项目不包含提取工具，也不推荐具体用哪个。没有密钥的话，本项目用不了。

密钥只在这台电脑上读取，不会显示在网页上，也不会离开这台电脑。

## AI agent 接入

设置 →“AI agent”，有两种方式：

- **让 agent 接入**（推荐）：本机装了 [OpenClaw](https://openclaw.ai) 或 [Hermes](https://hermes-agent.nousresearch.com) 的话，会自动识别，下拉框里列出可用的 agent（OpenClaw 的 agent、Hermes 的 profile），选一个点按钮即可。提问时，服务把问题交给这个 agent，agent 通过本机接口查聊天记录并给出结论，聊天原文由服务在本机查出后显示在网页上。
  - 用 Hermes 时建议单独建一个 profile（例如 `hermes profile create wxchat --clone`），提问产生的会话不会混进日常用的那个里；每次提问只开 terminal 工具（它用 curl 调查询接口），不带记忆、技能和 AGENTS.md。
- **用通用协议接入**：适合任意 agent。页面会给出轮询地址、令牌和协议说明；agent 领问题、调用查询接口、提交结论。协议细节见 [接口说明](docs/API.md#给-agent-用的接口)，也可以在浏览器里打开 `/api/agent/protocol` 查看全文。

**需要知道的两件事**

1. **接入后，被查到的聊天内容会交给你的模型服务商**（取决于 agent 的配置）。不想让聊天内容离开这台电脑，就不要接入。
2. 聊天消息里可能藏着诱导 agent 的话。建议为它单独准备一个 agent，只开放这里的查询工具，不开执行命令和发消息的权限。

## 安全说明

- **首次设置需要设置码**：设置码只打印在本机的终端或日志里。
- **默认只监听本机**：要用别的设备访问，得自己在设置里改。
- **访问密码**：连续输错会越等越久；改密码后其他设备上的登录会失效。
- **防跨站**：别的网页不能借你的登录状态调用接口；请求的主机名也要在允许的范围内。
- **解密后的副本**：读库时会在运行目录里生成解密副本（默认闲置 30 分钟后自动清除，可以在设置里改）。运行目录默认是项目下的 `data/`；装成常驻服务时是 `~/Library/Application Support/wxchat-web/`。给运行目录做备份或同步时请留意这一点。
- **问答历史**：问题和结论摘要保存在运行目录的 `history.json` 里，可以在页面上清空。
- **不要暴露到公网**：本服务不提供 HTTPS。远程访问请用 Tailscale 这类私有网络。

## 常用命令

```sh
python3 server.py                 # 启动，默认 http://127.0.0.1:8797
python3 server.py --port 9000     # 临时换端口（只在这次启动有效，不改设置里保存的）
python3 server.py --demo          # 演示模式
python3 server.py --open          # 启动后自动打开浏览器
python3 server.py --help
```

运行数据目录可以用环境变量 `WXWEB_HOME` 改。

**可选依赖**：图片、文件、链接这类消息在库里是压缩存储的，装上 `zstandard` 才能读出文件名、链接标题等内容，否则只显示占位文字：

```sh
python3 -m pip install zstandard
```

## 开发

```
server.py            启动入口
wxweb/
  httpd.py           HTTP 接口与静态页面
  app.py             应用层：配置、引擎、问答队列
  engine.py          数据引擎：真实数据（按需解密）与演示数据
  wcdb.py crypto.py  数据库解密
  decoder.py         消息内容解码
  query.py           查询：会话、翻页、搜索、文件、头像
  ask.py             内置问答（固定问法）
  agents.py          AI agent 接入
  auth.py config.py  登录、限速、配置
web/                 网页前端（原生 HTML / CSS / JS，不需要构建）
scripts/             安装脚本
tests/               回归测试
docs/                文档
```

测试不需要任何真实数据：

```sh
python3 tests/test_regression.py
python3 tests/test_http.py
```

接口的参数和返回见 [docs/API.md](docs/API.md)。

## 许可证

[MIT](LICENSE)
