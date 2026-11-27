#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OneBot v11 前置路由网关 v2

两种上游模式
------------
gate : 网关在 :6800 **监听**，协议端反向 WS 连进来（正式上线用）
tap  : 网关作为**客户端**连协议端的正向 WS（旁路观察，不改变生产）

下游
----
  type=ws   : 真实连接（qqbot:6700 / astrbot:6199/ws），双向：
              - 事件：网关按规则投给它
              - 动作：它发 {"action":...} 上来，网关转给上游，按 echo 回给发起方
  type=sink : 只记录，不连接（调试用）

关键点
------
1. echo 多路复用：每个下游的 echo 会被重写成 "<下游名>:<原echo>" 再发给上游，
   响应回来剥掉前缀、投回**发起方**。否则 A 的响应会投给 B，api() 全部超时。
2. meta_event 必须投给所有下游：AstrBot 靠 heartbeat 判活，收不到会认为适配器掉线。
3. 下游断线时事件**丢弃并计数**（不做缓存重放）：消息类事件过期即无意义，
   缓存重放会导致"上线后突然回一堆过期消息"。
"""

import asyncio
import json
import os
import sys
import time
from collections import deque

try:
    from websockets.asyncio.client import connect as ws_connect
    from websockets.asyncio.server import serve as ws_serve

    HDR_KW = "additional_headers"
except Exception:
    import websockets

    ws_connect = websockets.connect
    ws_serve = websockets.serve
    HDR_KW = "extra_headers"

from aiohttp import web

CFG = json.load(open(os.environ.get("GW_CONFIG", "/app/gw/config.json"), encoding="utf-8"))

MODE = CFG.get("upstream_mode", "gate")          # gate | tap
LISTEN_PORT = int(CFG.get("listen_port", 6800))
HTTP_PORT = int(CFG.get("http_port", 6801))
RULES = CFG["rules"]
DEDUPE_TTL = float(CFG.get("dedupe_ttl", 180))
RECONNECT = float(CFG.get("reconnect_ms", 3000)) / 1000.0
ACTION_TIMEOUT = float(CFG.get("action_timeout_ms", 30000)) / 1000.0

audit = deque(maxlen=int(CFG.get("audit_max", 800)))
seen = {}
pending = {}            # upstream_echo -> (downstream_name, orig_echo, deadline)
stats = {
    "events": 0, "dupes": 0, "dropped_no_downstream": 0, "throttled": 0,
    "actions_down": 0, "actions_up": 0, "action_timeouts": 0, "action_orphan": 0,
    "by_target": {}, "by_rule": {},
}
upstream = {"ws": None, "connected": False, "since": None, "connects": 0, "last_error": "", "peer": ""}


def now():
    return time.time()


def text_of(ev):
    msg = ev.get("message")
    if isinstance(msg, str):
        return msg
    if isinstance(msg, list):
        return "".join(
            p.get("data", {}).get("text", "")
            for p in msg
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


# ---------------- 去重 ----------------
def dedupe_key(ev):
    if ev.get("post_type") == "meta_event":
        return None
    mid = ev.get("message_id")
    if mid is not None:
        return "m:%s" % mid
    return "n:%s:%s:%s:%s:%s" % (
        ev.get("post_type"),
        ev.get("notice_type") or ev.get("request_type") or "",
        ev.get("group_id"),
        ev.get("user_id") or ev.get("operator_id"),
        ev.get("time", 0),
    )


def is_dupe(ev):
    k = dedupe_key(ev)
    if k is None:
        return False
    t = now()
    if len(seen) > 4000:
        for kk in [x for x, v in seen.items() if t - v > DEDUPE_TTL]:
            seen.pop(kk, None)
    if k in seen:
        stats["dupes"] += 1
        return True
    seen[k] = t
    return False


# ---------------- 规则 ----------------
def match(ev):
    txt = text_of(ev)
    for i, rule in enumerate(RULES):
        hit = True
        for k, v in (rule.get("when") or {}).items():
            if v is None:
                continue
            if k == "text_prefix":
                if not txt.startswith(v):
                    hit = False
                    break
            elif k == "group_in":
                if ev.get("group_id") not in v:
                    hit = False
                    break
            else:
                if ev.get(k) != v:
                    hit = False
                    break
        if hit:
            return list(rule.get("to") or []), (rule.get("name") or ("rule#%d" % i))
    return [], "默认(丢弃)"


def record(kind, title, rule, targets, text="", gid=None, uid=None):
    e = {"t": time.strftime("%H:%M:%S"), "kind": kind, "what": title,
         "rule": rule, "to": targets, "text": text[:60], "gid": gid, "uid": uid}
    audit.append(e)
    return e


# ---------------- 下游 ----------------
class Bucket:
    """令牌桶：只用于**正向**（事件下发）节流，逆向动作永远不排队。"""

    def __init__(self, per_sec, burst):
        self.rate = float(per_sec)
        self.burst = float(burst)
        self.tokens = float(burst)
        self.last = now()

    def allow(self):
        t = now()
        self.tokens = min(self.burst, self.tokens + (t - self.last) * self.rate)
        self.last = t
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class Downstream:
    def __init__(self, cfg):
        self.name = cfg["name"]
        self.kind = cfg.get("type", "ws")
        self.url = cfg.get("url", "")
        self.token = cfg.get("token", "")
        self.role = cfg.get("role", "Universal")
        self.ws = None
        self.received = deque(maxlen=100)
        lim = (CFG.get("limits") or {}).get(self.name) or {}
        self.bucket = Bucket(lim.get("per_sec", 0) or 1e9, lim.get("burst", 0) or 1e9)
        self.state = {"connected": self.kind == "sink", "connects": 0, "last_error": "",
                      "dropped": 0, "throttled": 0}

    def headers(self):
        # AstrBot(aiocqhttp) 的握手会同时校验 X-Self-ID / X-Client-Role / Authorization，
        # 少一个就 400（实测：只漏 X-Self-ID 也返回 400 Bad Request）
        h = {
            "User-Agent": "OneBot/11",
            "X-Self-ID": str(CFG.get("self_id", 3528887190)),
            "X-Client-Role": self.role,
        }
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        return h

    async def loop(self):
        if self.kind != "ws":
            return
        while True:
            try:
                async with ws_connect(self.url, open_timeout=10, ping_interval=20,
                                      **{HDR_KW: self.headers()}) as ws:
                    self.ws = ws
                    self.state.update(connected=True, last_error="")
                    self.state["connects"] += 1
                    log("[down] %s connected -> %s" % (self.name, self.url))
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except Exception:
                            continue
                        if msg.get("action"):
                            await self.on_action(msg)
            except Exception as e:
                self.state.update(connected=False, last_error=repr(e))
                log("[down] %s error: %r" % (self.name, e))
            finally:
                self.ws = None
                self.state["connected"] = False
            await asyncio.sleep(RECONNECT)

    async def on_action(self, msg):
        """下游要求执行动作 -> 转给上游，echo 加前缀以便回程定位。"""
        up = upstream["ws"]
        if up is None:
            stats["dropped_no_downstream"] += 1
            return
        orig = msg.get("echo")
        new_echo = "%s:%s" % (self.name, orig if orig is not None else int(now() * 1000))
        pending[new_echo] = (self.name, orig, now() + ACTION_TIMEOUT)
        stats["actions_down"] += 1
        record("action", msg.get("action"), self.name, ["upstream"],
               text=json.dumps(msg.get("params") or {}, ensure_ascii=False))
        try:
            await up.send(json.dumps({
                "action": msg.get("action"),
                "params": msg.get("params") or {},
                "echo": new_echo,
            }, ensure_ascii=False))
        except Exception as e:
            log("[act] forward failed %s: %r" % (self.name, e))

    async def deliver(self, ev):
        # 心跳永不限流：下游靠它判活，丢了会被误判成掉线
        is_meta = ev.get("post_type") == "meta_event"
        if not is_meta and not self.bucket.allow():
            self.state["throttled"] += 1
            stats["throttled"] += 1
            return
        if self.kind == "sink":
            self.received.append({"t": time.strftime("%H:%M:%S"), "text": text_of(ev)[:60],
                                  "post": ev.get("post_type"), "gid": ev.get("group_id")})
            return
        ws = self.ws
        if ws is None:
            self.state["dropped"] += 1
            stats["dropped_no_downstream"] += 1
            return
        try:
            await ws.send(json.dumps(ev, ensure_ascii=False))
            self.received.append({"t": time.strftime("%H:%M:%S"), "text": text_of(ev)[:60],
                                  "post": ev.get("post_type"), "gid": ev.get("group_id")})
        except Exception as e:
            self.state["dropped"] += 1
            log("[down] deliver to %s failed: %r" % (self.name, e))


DOWNS = {c["name"]: Downstream(c) for c in CFG.get("downstreams", [])}


async def handle_event(ev):
    stats["events"] += 1
    if is_dupe(ev):
        return
    targets, rule = match(ev)
    targets = [t for t in targets if t in DOWNS]
    for t in targets:
        stats["by_target"][t] = stats["by_target"].get(t, 0) + 1
    stats["by_rule"][rule] = stats["by_rule"].get(rule, 0) + 1
    is_meta = ev.get("post_type") == "meta_event"
    if not (is_meta and CFG.get("audit_skip_meta", True)):
        record("event", "%s/%s" % (ev.get("post_type"), ev.get("message_type") or ev.get("notice_type") or ev.get("meta_event_type") or ""),
               rule, targets, text=text_of(ev), gid=ev.get("group_id"),
               uid=ev.get("user_id") or ev.get("operator_id"))
    for t in targets:
        await DOWNS[t].deliver(ev)


async def handle_upstream_msg(raw):
    try:
        msg = json.loads(raw)
    except Exception:
        return
    if msg.get("post_type"):
        await handle_event(msg)
        return
    echo = msg.get("echo")
    if echo is None:
        return
    p = pending.pop(str(echo), None)
    if not p:
        stats["action_orphan"] += 1
        return
    name, orig, _ = p
    d = DOWNS.get(name)
    if d is None or d.ws is None:
        stats["action_timeouts"] += 1
        return
    out = {k: v for k, v in msg.items() if k != "echo"}
    out["echo"] = orig
    stats["actions_up"] += 1
    try:
        await d.ws.send(json.dumps(out, ensure_ascii=False))
    except Exception as e:
        log("[act] reply to %s failed: %r" % (name, e))


# ---------------- 上游 ----------------
async def upstream_loop():
    url = CFG["upstream"]["url"]
    headers = {"User-Agent": "OneBot/11", "X-Client-Role": "Universal"}
    if CFG["upstream"].get("token"):
        headers["Authorization"] = "Bearer " + CFG["upstream"]["token"]
    while True:
        try:
            async with ws_connect(url, open_timeout=10, ping_interval=20,
                                  **{HDR_KW: headers}) as ws:
                upstream.update(ws=ws, connected=True, since=now(), last_error="", peer=url)
                upstream["connects"] += 1
                log("upstream(tap) connected: %s" % url)
                async for raw in ws:
                    await handle_upstream_msg(raw)
        except Exception as e:
            upstream.update(connected=False, last_error=repr(e))
            log("upstream(tap) error: %r" % (e,))
        finally:
            upstream["ws"] = None
        await asyncio.sleep(RECONNECT)


async def on_client(ws):
    peer = str(getattr(ws, "remote_address", "?"))
    upstream.update(ws=ws, connected=True, since=now(), last_error="", peer=peer)
    upstream["connects"] += 1
    log("upstream(gate) client connected: %s" % peer)
    try:
        async for raw in ws:
            await handle_upstream_msg(raw)
    except Exception as e:
        log("upstream(gate) error: %r" % (e,))
    finally:
        if upstream["ws"] is ws:
            upstream.update(ws=None, connected=False)
        log("upstream(gate) client gone: %s" % peer)


# ---------------- HTTP ----------------
INDEX = """<!doctype html><meta charset=utf-8><title>OneBot 前置路由网关</title>
<style>
body{font:13px/1.6 system-ui,sans-serif;margin:0;background:#0f1117;color:#d7dbe0}
header{padding:12px 20px;background:#161a23;border-bottom:1px solid #252b38}
h1{font-size:15px;margin:0 0 6px}h2{font-size:12px;color:#8b95a7;margin:16px 20px 6px}
.k{color:#8b95a7}.v{color:#7ee787}.bad{color:#ff7b72}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{padding:4px 10px;text-align:left;border-bottom:1px solid #1e242f;white-space:nowrap}
th{color:#8b95a7;font-weight:500;background:#11151c}
td.txt{white-space:normal;max-width:430px}
.pill{display:inline-block;padding:1px 7px;border-radius:9px;font-size:11px;margin-right:3px}
.q{background:#1f6feb33;color:#79c0ff}.a{background:#2ea04333;color:#7ee787}
.act{background:#bb800933;color:#e3b341}
</style>
<header><h1>OneBot v11 前置路由网关</h1>
<div class=k>模式 <b id=md></b> &nbsp;|&nbsp; 上游 <span id=up></span> &nbsp;|&nbsp;
事件 <span class=v id=ne>0</span> 去重 <span id=nd>0</span>
动作↑<span id=au>0</span>↓<span id=ad>0</span> 丢弃 <span id=dd>0</span></div></header>
<h2>下游</h2>
<table><thead><tr><th>名字</th><th>状态</th><th>收到</th><th>丢弃</th></tr></thead><tbody id=ds></tbody></table>
<h2>审计流（最近 30 条）</h2>
<table><thead><tr><th>时间</th><th>类</th><th>内容</th><th>规则</th><th>去向</th><th>文本</th></tr></thead><tbody id=tb></tbody></table>
<script>
const P={qqbot:'q',astrbot:'a'};
async function tick(){
 const r=await fetch('/api/state'),s=await r.json();
 md.textContent=s.mode;
 up.innerHTML=s.upstream.connected?'<span class=v>已连接</span> '+(s.upstream.peer||''):'<span class=bad>断开</span> '+s.upstream.last_error;
 ne.textContent=s.stats.events;nd.textContent=s.stats.dupes;
 au.textContent=s.stats.actions_up;ad.textContent=s.stats.actions_down;dd.textContent=s.stats.dropped_no_downstream;
 ds.innerHTML=Object.entries(s.downstreams).map(([k,v])=>
  `<tr><td>${k}</td><td class=${v.connected?'v':'bad'}>${v.connected?'在线':'离线'}${v.last_error?' '+v.last_error:''}</td><td>${v.received}</td><td>${v.dropped}</td></tr>`).join('');
 tb.innerHTML=s.audit.map(e=>`<tr><td>${e.t}</td>
  <td><span class="pill ${e.kind==='action'?'act':''}">${e.kind}</span></td><td>${e.what}</td><td>${e.rule}</td>
  <td>${e.to.map(x=>`<span class="pill ${P[x]||''}">${x}</span>`).join('')||'-'}</td>
  <td class=txt>${(e.text||'').replace(/[<>&]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]))}</td></tr>`).join('');
}
setInterval(tick,1500);tick();
</script>"""


async def http_index(_r):
    return web.Response(text=INDEX, content_type="text/html")


async def http_state(_r):
    return web.json_response({
        "mode": MODE,
        "upstream": {"connected": upstream["connected"], "peer": upstream["peer"],
                     "connects": upstream["connects"], "last_error": upstream["last_error"]},
        "stats": stats,
        "downstreams": {k: {"connected": v.state["connected"], "connects": v.state["connects"],
                            "last_error": v.state["last_error"],
                            "received": len(v.received), "dropped": v.state["dropped"],
                            "throttled": v.state["throttled"]}
                        for k, v in DOWNS.items()},
        "audit": list(audit)[-30:][::-1],
    })


async def http_inject(req):
    ev = await req.json()
    ev.setdefault("time", int(now()))
    ev.setdefault("self_id", CFG.get("self_id", 3528887190))
    await handle_event(ev)
    return web.json_response({"ok": True})


async def http_selftest(req):
    """自测逆向链路：让指定下游发一个动作，走网关转到上游，看响应是否回到发起方。
    参数：?down=qqbot&action=get_login_info，POST body 可带 {"params": {...}} 与 {"echo": "..."}"""
    name = req.query.get("down", "qqbot")
    action = req.query.get("action", "get_login_info")
    body = {}
    try:
        if req.can_read_body:
            body = await req.json()
    except Exception:
        body = {}
    d = DOWNS.get(name)
    if d is None:
        return web.json_response({"ok": False, "error": "no such downstream"}, 404)
    await d.on_action({
        "action": action,
        "params": body.get("params") or {},
        "echo": body.get("echo", "selftest"),
    })
    return web.json_response({"ok": True, "note": "已发出，回程结果看审计流/日志"})


async def main():
    app = web.Application()
    app.router.add_get("/", http_index)
    app.router.add_get("/api/state", http_state)
    app.router.add_post("/api/inject", http_inject)
    app.router.add_post("/api/selftest", http_selftest)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", HTTP_PORT).start()
    log("audit UI on :%d" % HTTP_PORT)

    tasks = [asyncio.create_task(d.loop()) for d in DOWNS.values() if d.kind == "ws"]

    if MODE == "gate":
        async with ws_serve(on_client, "0.0.0.0", LISTEN_PORT):
            log("MODE=gate, waiting for protocol endpoint on :%d" % LISTEN_PORT)
            await asyncio.gather(*tasks) if tasks else await asyncio.Future()
    else:
        log("MODE=tap, attaching to %s" % CFG["upstream"]["url"])
        await asyncio.gather(upstream_loop(), *tasks)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
