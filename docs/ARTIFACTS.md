# 东西都在哪

这份是给"三个月后又忘了"准备的。

上游作者 2026-11-09 收了律师函、仓库转私有，NapCatQQ 也停更了。这些东西不会再有更新，丢了就真没了，所以位置、大小、哈希都写在这。

## 协议端镜像（SnowLuma）

`motricseven7/snowluma:latest`，镜像 ID `72d9d31597…`，2026-09-26 构建的。

压缩包 730,691,584 字节，sha256 `402c68dc…`。里头是官方 Linux QQ 3.2.32-52194（deb 的 sha256 `d085dd89…`）、一个用 ptrace 注入的 hook、还有 Xvfb+noVNC 那套桌面。没有授权服务器，没有激活校验，也没有遥测上报——镜像里 40 个外连地址我扫过一遍，全是腾讯自家的域名加一个第三方点歌接口。

存了三份：

- 桌面母本：`C:\Users\Administrator\Desktop\docker-snowluma-1.14.20.tar\docker-snowluma-1.14.20.tar`。注意这是"目录套一层同名文件"，别只拷里面那个就走了。
- D 盘副本：`D:\qqbot-backup\snowluma\docker-snowluma-1.14.20.tar`，复制完 sha256 对过。
- VPS 的 docker 仓库里也有（`docker images` 能看见 `72d9d31597df`），随时能 `docker save` 再导一份。

**家里 NAS 现在别用。** 11-28 看了一眼，hinas 一块存储盘都没挂：`/proc/mdstat` 是空的，`/mnt/pool` 根本不存在，只剩 7G eMMC。往那上面放等于往系统盘塞。等盘回来再把 D 盘那份同步过去。

要恢复就是 `docker load -i`，然后 `docker compose -f /opt/snowluma/docker-compose.yml up -d`，最后扫码登录。

## 被换掉的 NapCat

镜像 `napcat-voicefix:v4.18.42-proxy`，里面是 QQ 3.2.34-53644。

整包备份在 `D:\qqbot-backup\napcat-v4.18.42-proxy.tar.gz`，1,038.9 MB。是不是这个镜像我验过——`docker save` 把 manifest 写在包尾，解开看 `RepoTags` 对得上。

配置单独留了一份：`AI-Sandbox\napcat-backup\napcat-config-20261128.tar.gz`，13.6 KB，里面有 `onebot11_*.json` 和 compose。

恢复要重新扫码，登录态没备份（本来也失效了）。

## 网关

版本 v1.0.0，跑在 VPS 容器 `ob-gateway` 里，代码在 `/opt/gateway-demo/`。

没做自己的镜像，直接借 `qqbot-agent:latest` 跑（那镜像里自带 aiohttp 和 websockets，够用）。真正的配置在 `/opt/gateway-demo/config.json`，里面有 token，所以没进 git。

## 现场文档

- `snowluma-analysis/NapCat-vs-SnowLuma.md` —— 两个框架怎么不一样、掉线到底是什么、换完的实际数据
- `snowluma-analysis/ANALYSIS.md` —— 把 SnowLuma 镜像拆开看的记录：启动链、注入怎么做、哪些地方有风险
- `snowluma-analysis/gateway/README.md` —— 网关自己怎么用
- `ops-log/20261128-*.md` —— 那天晚上四份操作留痕

## 各处的入口

- SnowLuma 控制台 `http://103.236.91.136:7099/`（NAT 7099 → 6099）
- 看桌面 / 扫码：ssh 隧道 `-L 6082:127.0.0.1:6082`，然后 `http://127.0.0.1:6082/vnc.html`，VNC 口令只认前 8 位
- 网关看板：ssh 隧道 `-L 6801:127.0.0.1:6801`，然后 `http://127.0.0.1:6801/`
- 机器人管理面板 `http://103.236.91.136:8800/`（nginx 8080 转面板 8300）

⚠️ 协议端一重启就丢登录态。QQ 登录页那个「自动登录」默认是没勾的，重启就回到扫码页，得重新扫。改配置之前先想清楚值不值得重启。
