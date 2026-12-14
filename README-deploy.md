# 迁移到云端（Render 免费实例）操作手册

目标：把 `seo.terracemax.com` 的测评服务从「你这台电脑 + cloudflared 隧道」搬到 Render 免费 Web Service，
电脑关机也能用。代码零依赖（纯标准库），镜像就是 `python:3.12-slim` + 源码，构建约 1 分钟。

> 为什么不是 Hugging Face：本机实测 `huggingface.co` 的 443 端口在国内被完全拦死（TCP 不通），
> 注册、建 Space、git push 全都做不了。Render 的 `dashboard.render.com`、`api.render.com`、
> `*.onrender.com` 三个域名实测均可直连（2 秒内 200/301），且免费额度不需要信用卡。

## 现状 → 目标

| | 现在 | 迁移后 |
|---|---|---|
| 服务跑在 | 你的电脑（`127.0.0.1:8080`） | Render 新加坡节点（Docker 容器） |
| 域名解析 | `seo` CNAME → `cfargotunnel.com`（橙色云） | `seo` CNAME → `terracemax-seo.onrender.com`（灰色云 / DNS only） |
| 电脑关机 | 站点 1033 错误 | 正常（Render 7×24） |
| 冷启动 | 无 | 闲置 15 分钟后休眠，下次访问约 50 秒唤醒（已配 Cloudflare Worker 每 10 分钟探活规避） |
| 浏览器层指标 | 用本机 Edge 采 LCP/CLS | 容器内没有 Edge，自动跳过（`AUDIT_NO_BROWSER=1`，前端默认勾「快速模式」） |

## 一、准备仓库（二选一）

**A. GitHub（推荐）**：新建一个空仓库 `terracemax-seo`（Public 即可），把本目录 `git push` 上去。
`render.yaml` 已就绪，Render 会读它自动建服务。

**B. Gitee**：Render 的「Public Git repository」只稳定支持 GitHub / GitLab / Bitbucket，
Gitee 不一定能克隆通过，建议优先 A。

## 二、部署

1. 打开 <https://dashboard.render.com/> → 注册（邮箱即可，不需要信用卡）。
2. **New → Blueprint**（或 New → Web Service 手动填）→ 选这个仓库。
3. Blueprint 会自动读到 `render.yaml`：Docker、free 计划、新加坡、健康检查 `/healthz`。
4. 点 Apply，等 2—4 分钟构建完成，拿到 `https://terracemax-seo.onrender.com`。
5. 自测：
   ```bash
   curl -s https://terracemax-seo.onrender.com/healthz
   # {"ok": true, "no_browser": true, "max_pages": 12, "ts": ...}
   curl -s -X POST https://terracemax-seo.onrender.com/api/audit \
        -H "Content-Type: application/json" -d '{"url":"https://sunscene.net","fast":true,"async":true}'
   # {"job_id": "...", "status": "queued"}
   ```

## 三、切域名

Cloudflare → DNS → 把 `seo` 这条记录改成：

| 类型 | 名称 | 内容 | 代理状态 |
|---|---|---|---|
| CNAME | seo | `terracemax-seo.onrender.com` | **仅 DNS（灰云）** |

灰云是为了让 Render 自己签发证书（Render 也支持橙云，但要先把 SSL 模式设成 Full，且多一层 100 秒代理上限，不必要）。

然后 Render 控制台 → 该服务 → Settings → Custom Domains → 添加 `seo.terracemax.com`，
等 1—3 分钟证书签发完成。

## 四、防休眠（可选但建议）

Cloudflare Worker 定时探活，每 10 分钟一次，免费额度内：

```bash
cd deploy/keepalive
npx wrangler deploy
```

`wrangler.toml` 里 `TARGET` 改成你的 onrender 域名。部署后 Workers → Triggers 里能看到 cron `*/10 * * * *`。
（750 小时/月 = 恰好够一个实例常开 720 小时，注意别在同一账号再开第二个免费服务。）

## 五、回滚

隧道这套东西全部保留，随时可切回：

1. Cloudflare DNS 把 `seo` 改回 CNAME → `eab22429-52e3-4912-b336-6840c39de648.cfargotunnel.com`（橙色云）。
2. 双击 `C:\Users\LENOVO\Tools\seo-tunnel\启动常驻.cmd`。
3. 删除 Worker 的 cron（避免探活打到已下线域名）。

## 六、迁移后可以做的清理

- HKCU Run 项 `TerraceMaxSEO` 可以删（不再需要开机自启）。
- 本机 8080 端口空出来。
- 备注：`alipay_orders.sqlite3` 是收费模式的本地订单库，容器磁盘是临时的，真要开收费得换云数据库。
