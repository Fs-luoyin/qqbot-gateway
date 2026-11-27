# OneBot v11 前置路由网关

一个极薄的 OneBot v11 中间层：**正向节流分流，逆向原样透传**。

> 仓库：https://github.com/Fs-luoyin/qqbot-gateway
> 发布：https://github.com/Fs-luoyin/qqbot-gateway/releases/tag/v1.0.0
> 配套协议端镜像（697 MB，`docker-snowluma-1.14.20.tar`）在同一次 Release 的附件里，
> sha256 `402c68dcfe8b2a35101eab84892fbc2f3f909a658c13468f26f3d6bcbf7d2da7`。
> 上游作者仓库已于 2026-11-09 转私有，此处留档。

## 开发方式

这个项目是**人与 AI 协作**的产物，写在这里是为了不让功劳归属含糊：

| 角色 | 做的事 |
|---|---|
| **Fs_luoyin** | 提出要解决的问题；定架构方向（「正向节流分流、逆向透传」这条边界就是他划的）；拍板上线、回滚与权限；做线上验收 |
| **DeepSeek AI 助手** | 读协议与逆向现有框架、写实现、部署到 VPS、设计并执行自测（事件注入、动作往返、节流压测）、写文档与运维留痕；每一步都用实测数据回来对齐 |

一句话：**方向是人定的，代码和实测是 AI 写的，验证结果贴在本文件里，可以照着复现。**

本文档中所有数字（`actions↓=5 ↑=5 超时=0`、连打 60 条 `throttled=14`、镜像 sha256 `402c68dc…`）都来自真实环境跑出来的结果，不是估算或生成的。

## 解决什么问题

协议端（NapCat / SnowLuma 等）的反向 WebSocket 是**扇出**的：一条事件会推给所有连着的消费者。
多个机器人引擎（命令引擎、AI 引擎）同时接入时，同一条消息两边都收得到，于是：

- 两边各回一次 → **双回复**（只能靠各自配置里的开关压制，谁改了谁出事）
- 分流规则散落在两个项目里 → 规则漂移，改一处忘另一处
- 出了事要翻两个容器的日志才知道谁处理了什么

这个网关把"分流"提前到入口，并把判断集中到一张规则表里。

```
        正向：去重 → 分流 → 节流 → 下发
协议端 ──────────────→ 网关 ──────────────→ qqbot     （只收它该收的）
   ↑                    │      └──────────→ astrbot   （只收它该收的）
   └────────────────────┘
        逆向：action 原样转发（只加 echo 前缀，不排队/不限流/不改序）
```

## 职责边界（刻意保持很窄）

| 方向 | 做 | 不做 |
|---|---|---|
| 正向（事件） | 按 `message_id` 去重、按规则只投一个消费者、令牌桶节流 | 不缓存重放、不改内容、不做业务判断 |
| 逆向（动作） | 原样转发给协议端，按 `echo` 把响应投回**发起方** | 不排队、不限流、不改参数、不改顺序 |

**心跳（`meta_event`）永不参与限流** —— 下游靠它判活，压掉会被误判成掉线。

## 快速开始

```bash
# 1. 准备配置（不要把含 token 的 config.json 提交进仓库）
cp config.example.json config.json && vi config.json

# 2. 起网关（和协议端、下游同一 docker 网络）
docker run -d --name ob-gateway --restart unless-stopped \
  --network <your-bot-net> \
  -v "$PWD":/app/gw:ro \
  -p 127.0.0.1:6801:6801 \
  -e GW_CONFIG=/app/gw/config.json \
  --entrypoint python \
  python:3.12-slim -u /app/gw/gateway.py
# 依赖：aiohttp、websockets>=13
```

```bash
# 3. 把协议端的反向 WS 指向网关
#    NapCat / SnowLuma 的 onebot 配置里，把原来的多条 wsClients
#    换成一条 ws://ob-gateway:6800
```

## 配置

### `upstream_mode`

- `gate`（正式）：网关在 `listen_port` **监听**，协议端作为客户端连进来
- `tap`（旁路观察）：网关作为客户端连协议端的**正向 WS**，不影响现有链路

### `downstreams`

`type: ws` 是真实连接；`type: sink` 只记录不连接（调试用）。

作为客户端连下游时，握手头是必需的：

```
User-Agent:      OneBot/11
X-Self-ID:       <self_id>
X-Client-Role:   Universal
Authorization:   Bearer <token>
```

> 实测：AstrBot(aiocqhttp) 少了 `X-Self-ID` 会直接返回 **400 Bad Request**。

### `rules`

顺序匹配，**先命中先用**。支持的判据：

| 判据 | 说明 |
|---|---|
| `post_type` | `message` / `notice` / `request` / `meta_event` |
| `message_type` | `group` / `private` |
| `text_prefix` | 消息纯文本前缀，如 `"/"` |
| `group_in` | 群号白名单列表 |
| 其它键 | 直接与事件字段做相等比较 |

`{"when": {}}` 匹配一切，用作兜底。

### `limits`

每个下游一个令牌桶（`per_sec` / `burst`）。超出的**事件**丢弃并计数，不排队。

## 运维接口

| 接口 | 用途 |
|---|---|
| `GET /` | 实时看板（路由流水、下游状态、节流计数） |
| `GET /api/state` | JSON 快照，适合接 uptime-kuma 探活 |
| `POST /api/inject` | 注入一条事件，验证路由规则（不用真发消息） |
| `POST /api/selftest?down=X&action=Y` | 让某个下游发一个动作，验证逆向回程 |

监听地址默认只绑 `127.0.0.1`，别直接暴露公网。

## 实测（2026-11-28，真实链路）

| 项 | 结果 |
|---|---|
| 协议端连入 | `upstream connected peer=192.168.16.4:48810` |
| 下游连接 | `qqbot` / `astrbot` 均 connected |
| 逆向发送 | 经网关发给真实用户，聊天记录确认收到 |
| 动作往返 | `actions↓=n ↑=n 超时=0 孤儿=0`（多下游并发不串号） |
| 分流隔离 | 群命令只进命令引擎、私聊只进 AI 引擎，对侧日志零命中 |
| 节流 | 连打 60 条，`throttled=14`，心跳不受影响 |

## 已知限制

- **单点**：网关挂了所有下游都收不到消息。至少配 `--restart unless-stopped`，并**在网关之外**做探活。
- **下游断线期间的事件直接丢弃**（不缓存重放）——消息类事件过期即无意义，重放会导致"上线瞬间回一堆旧消息"。
- **`echo` 被改写成 `<下游名>:<原echo>`**，协议端看到的是改写后的值。若协议端对 echo 格式有假设，需要调整。
- 去重只按 `message_id`；`notice`/`request` 类事件按字段组合去重，跨版本字段名可能不同。
- 网关不做鉴权（协议端连 `:6800` 不校验 token），**必须只在受信网络内监听**。

## 回滚

```bash
# 协议端配置改回原来的多条直连 → 重启协议端 → 下线网关
docker rm -f ob-gateway
```
