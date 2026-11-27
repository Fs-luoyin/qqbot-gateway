# 产物清单（怕以后找不到就看这里）

> 最后更新：2026-11-28
> 背景：SnowLuma 作者于 2026-11-09 收到腾讯律师函后仓库转私有，NapCatQQ 同步停更。
> 下面这些产物**不会再有任何上游更新**，本清单就是它们的"身份证"。

## 1. 协议端镜像（SnowLuma）

| 项 | 值 |
|---|---|
| 镜像 | `motricseven7/snowluma:latest` |
| Image ID | `sha256:72d9d31597df0741e84747282e979642405d1afb6c2f83b53add601bafdb4a99` |
| 构建时间 | 2026-09-26（镜像内 `Created` 字段） |
| 压缩包大小 | 730,691,584 字节（696.84 MiB） |
| **sha256** | `402c68dcfe8b2a35101eab84892fbc2f3f909a658c13468f26f3d6bcbf7d2da7` |
| 内含 | 官方 Linux QQ `3.2.32-52194`（deb，sha256 `d085dd89…`）+ ptrace hook + Xvfb/noVNC 桌面 |
| 无 | 授权服务器、激活校验、遥测上报（全镜像 40 个外连地址扫描确认） |

**现存副本**

| 位置 | 说明 |
|---|---|
| `C:\Users\Administrator\Desktop\docker-snowluma-1.14.20.tar\docker-snowluma-1.14.20.tar` | **母本**（目录套同名文件，注意别只拷内层） |
| `D:\qqbot-backup\snowluma\docker-snowluma-1.14.20.tar` | 异地盘副本，2026-11-28 复制后 sha256 校验一致 |
| VPS Docker 本地镜像仓库 | `docker images` 里有 `72d9d31597df`，可 `docker save` 重新导出 |

> ⚠️ 2026-11-28 实测：家里 NAS（hinas）**当前没有挂任何存储盘**（`/proc/mdstat` 为空、`/mnt/pool` 不存在、只剩 7G eMMC），**不要往它上面放归档**。等盘挂回来再把 D 盘那份同步过去。

**恢复方式**

```bash
gunzip -c docker-snowluma-1.14.20.tar.gz | docker load      # 若是 .tar 直接 docker load -i
docker tag <IMAGE_ID> motricseven7/snowluma:latest
docker compose -f /opt/snowluma/docker-compose.yml up -d
```

## 2. 被替换掉的旧协议端（NapCat，已从 VPS 移除）

| 项 | 值 |
|---|---|
| 镜像 | `napcat-voicefix:v4.18.42-proxy`（内嵌 QQ `3.2.34-53644`） |
| 备份 | `D:\qqbot-backup\napcat-v4.18.42-proxy.tar.gz`（1,038.9 MB，gzip） |
| 校验 | 包尾 `manifest.json` 的 `RepoTags` 已确认匹配 |
| 配置备份 | `AI-Sandbox\napcat-backup\napcat-config-20261128.tar.gz`（13.6 KB，含 `onebot11_*.json`） |
| 恢复 | `gunzip -c … | docker load` → 恢复 compose 服务段 → **重新扫码** |

## 3. 前置路由网关（本项目）

| 项 | 值 |
|---|---|
| 版本 | v1.0.0（git tag） |
| 部署位置 | VPS 容器 `ob-gateway`，代码 `/opt/gateway-demo/` |
| 运行时 | 复用 `qqbot-agent:latest` 镜像（自带 aiohttp + websockets） |
| 真配置 | `/opt/gateway-demo/config.json`（含 token，**不进仓库**） |
| 仓库 | `AI-Sandbox\snowluma-analysis\gateway` |

## 4. 现场文档

| 文件 | 内容 |
|---|---|
| `snowluma-analysis/NapCat-vs-SnowLuma.md` | 两个框架的架构对比、机制分析、落地记录、验证清单 |
| `snowluma-analysis/ANALYSIS.md` | SnowLuma 镜像只读逆向报告（启动链、注入细节、风险面） |
| `snowluma-analysis/gateway/README.md` | 网关设计与运维说明 |
| `ops-log/20261128-*.md` | 当晚 4 份操作留痕（切换、删 NapCat、面板适配、自测） |

## 5. 关键坐标（忘了从哪进）

| 东西 | 地址 |
|---|---|
| SnowLuma 控制台 | `http://103.236.91.136:7099/`（NAT 7099 → 6099） |
| 看桌面 / 扫码 | ssh 隧道 `-L 6082:127.0.0.1:6082` → `http://127.0.0.1:6082/vnc.html`，VNC 口令取前 8 位 |
| 网关看板 | ssh 隧道 `-L 6801:127.0.0.1:6801` → `http://127.0.0.1:6801/` |
| 机器人管理面板 | `http://103.236.91.136:8800/`（nginx 8080 → 面板 8300） |

> ⚠️ 协议端**重启会丢登录态**（QQ 登录页的「自动登录」默认没勾），每次重启都要重扫码。
