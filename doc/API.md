---
name: api
description: 控制台的令牌接口: 认证, 权限和每个接口的请求与响应
metadata:
  version: "1.0.0"
  lang: "zh-CN"
---

# 令牌接口

本文说明 `/api/v1/*`, 给脚本和其他控制台(集中管理页)使用. 浏览器页面用的 `/api/*` 会话接口不在本文范围, 也不保证稳定.

## 认证

1. 在集中管理页的 API 令牌卡片生成令牌. 令牌形如 `vpss_...`, 只在生成时显示一次, 服务器只保存它的 SHA-256.
2. 主页的集中管理开关关闭时, 所有令牌接口返回 403 `feature_closed`.
3. 每个请求带请求头 `Authorization: Bearer <令牌>`. 不需要会话 Cookie, 也不受"要求客户端证书"和同源检查限制; 控制台访问地址限制照常生效.
4. 令牌错误按登录失败计数, 达到次数后来源地址被封禁(返回 429, `retryAfter` 是剩余秒数). 令牌接口只受来源地址自己的封禁限制, 不受密码登录的全局暂停影响.
5. 权限分两种: `read` 只能调用下表的读接口; `write` 还能调用写接口. 只读令牌调用写接口返回 403 `read_only_token`.

令牌最多 20 个. 安全记录里写着每个令牌的生成, 删除, 以及它触发的写操作; 令牌列表显示最近一次使用的时间和来源地址.

## 接口

请求和响应都是 JSON. 成功返回 200; 失败返回 4xx/5xx 和 `{"error": "<代码>"}`. 因某一项输入被拒绝时还可能带 `field`(请求体里的键, 嵌套用点号)和 `reason`(`required`, `type`, `format`, `range`, `too_long`, `too_short`, `exists`, `not_found`, `past`, `port_in_use` 之一); `error` 代码不受影响.

| 方法和路径 | 权限 | 作用 |
| --- | --- | --- |
| `GET /api/v1/status` | read | 主机名, 版本, 服务器标识, 内核, 资源(同 `monitor`, 不含走势), 本周期总流量, 本项目相关服务的状态, 失败的服务 |
| `GET /api/v1/monitor` | read | 资源监控页的全部数据, 含 24 小时走势(12 段和 24 段平均值) |
| `GET /api/v1/services` | read | 全部 systemd 服务: `unit`, `load`, `active`, `sub`, `description`, `enabled` |
| `GET /api/v1/upgrade` | read | 经接口或系统页启动的升级是否在运行(`running`), 当前版本, 本机安装包类型(`variant`), 上次升级的退出码(`lastExit`, 没有记录时为 `null`), 升级输出的最后 40 行 |
| `POST /api/v1/services/restart` | write | 重启正在运行的本项目服务(`systemctl try-restart`, 已停止的保持停止), 请求体 `{"unit": "<名称>.service"}`; 只接受 `/etc/systemd/system` 中已安装的 `vps-server*.service` 和 `frpc@*.service`, 其他返回 403 `unit_not_allowed`; 重启控制台自己时立即返回 |
| `POST /api/v1/upgrade` | write | 在后台升级到最新正式版, 或 `{"version": "v7.2.0"}` 指定版本; `variant` 可选 `online` 或 `offline`, 默认用本机安装时的类型(没有记录时为 `offline`). 已有升级或安装在运行时返回 409 `busy` |
| `POST /api/v1/backup` | write | 做一份手动配置备份, 返回 `{"name": "<文件名>"}` |
| `GET /api/v1/latency` | read | 线路质量的测量目标和统计: `name`, `host`, `port`, `source`(`local` 或 `fleet`), `rtt` 和 `jitter`(毫秒, 全部丢失时 `rtt` 为 `null`), `loss`(%), `sent`(发送次数); 查询参数 `window`(`hour`, `day`, `week`, `peak`, 默认 `day`)和 `tz`(东为正的时区分钟数, 用于晚高峰). 线路质量关闭时返回 403 `feature_closed` |
| `POST /api/v1/latency/targets` | write | 替换集中管理下发的测量目标, 请求体 `{"targets": [{"name": "...", "host": "...", "port": 443}]}`(最多 64 个); 本机自己添加的目标不变, 返回 `{"targets": <数量>}` |

升级和面板里的升级命令一样: 先验证发布签名, 再运行包里的安装器, 控制台会重启一次. 升级从 GitHub 下载; 连不上 GitHub 的主机仍要按 README 的 [升级](../README.md#升级) 手动传文件.

## 示例

```bash
TOKEN=vpss_...
curl -sk -H "Authorization: Bearer $TOKEN" https://203.0.113.5:20000/api/v1/status
curl -sk -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"unit": "vps-server-proxy.service"}' https://203.0.113.5:20000/api/v1/services/restart
```

控制台默认用自签名证书, 上面用 `-k` 跳过校验. 脚本应改用 `--pinnedpubkey` 或换成有效证书(IP 证书或域名转发).
