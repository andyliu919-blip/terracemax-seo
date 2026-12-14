#!/usr/bin/env python3
"""一键把 site-auditor-web 部署到 Render 免费实例（纯标准库）。

用法（PowerShell / bash 都行）：

  GH_TOKEN=ghp_xxx RENDER_API_KEY=rnd_xxx python deploy/deploy_all.py
  # 可选：CF_TOKEN=xxx 一并改 Cloudflare DNS
  # 可选：--repo-name=terracemax-seo --service=terracemax-seo

只做四件事：
  1. 用 GH_TOKEN 在 GitHub 建仓库（存在则复用）
  2. git init / commit / push（自动绕过本机代理，github.com 需直连）
  3. 调 Render API 建 Docker Web Service（free / singapore / healthz）
  4. 轮询首个部署结果，打印 onrender 域名
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

GH_TOKEN = os.environ.get("GH_TOKEN", "").strip()
RENDER_KEY = os.environ.get("RENDER_API_KEY", "").strip()
CF_TOKEN = os.environ.get("CF_TOKEN", "").strip()

REPO_NAME = "terracemax-seo"
SERVICE_NAME = "terracemax-seo"
DOMAIN = "seo.terracemax.com"
ZONE_NAME = "terracemax.com"


def env_without_proxy():
    e = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        e.pop(k, None)
    e["NO_PROXY"] = "*"
    return e


# 本机环境里 HTTPS_PROXY 指向工具代理，会拦掉 api.render.com（握手超时）——一律直连
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(method, url, token=None, payload=None, headers=None, timeout=60, retries=2):
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "terracemax-deploy/1.0"}
    if payload is not None:
        data = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
    if token:
        hdrs["Authorization"] = "Bearer " + token
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with _OPENER.open(req, timeout=timeout) as r:
                body = r.read().decode("utf-8", "replace")
                return r.status, (json.loads(body) if body.strip() else None)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(body)
            except Exception:
                return exc.code, body
        except Exception as exc:  # 网络抖动：退避重试
            last = exc
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError("%s %s 失败：%s" % (method, url, last))


def run(cmd, cwd=None, check=True):
    p = subprocess.run(cmd, cwd=cwd, env=env_without_proxy(),
                       capture_output=True, text=True)
    if check and p.returncode != 0:
        raise RuntimeError("%s 失败：%s\n%s" % (" ".join(cmd[:3]), p.stderr.strip()[:800], p.stdout.strip()[:400]))
    return p


def step(msg):
    print("\n=== %s" % msg, flush=True)


# ---------------------------------------------------------------- 1. GitHub
def gh_user():
    code, body = http("GET", "https://api.github.com/user", GH_TOKEN)
    if code != 200:
        raise SystemExit("GitHub Token 无效（HTTP %s）：%s" % (code, body))
    return body["login"]


def ensure_repo(user):
    code, body = http("GET", "https://api.github.com/repos/%s/%s" % (user, REPO_NAME), GH_TOKEN)
    if code == 200:
        print("仓库已存在：%s" % body["html_url"])
        return body["html_url"]
    code, body = http("POST", "https://api.github.com/user/repos", GH_TOKEN, {
        "name": REPO_NAME,
        "private": False,
        "description": "TerraceMax 跨境独立站智能诊断（纯标准库 Python，Render Docker）",
        "has_issues": True,
    })
    if code not in (201, 200):
        raise SystemExit("建仓失败（HTTP %s）：%s" % (code, body))
    print("已创建：%s" % body["html_url"])
    return body["html_url"]


def push_code(user):
    url = "https://x-access-token:%s@github.com/%s/%s.git" % (GH_TOKEN, user, REPO_NAME)
    if not os.path.isdir(os.path.join(PROJECT, ".git")):
        run(["git", "init", "-b", "main"], cwd=PROJECT)
    run(["git", "add", "-A"], cwd=PROJECT)
    run(["git", "-c", "user.name=terracemax-bot", "-c", "user.email=bot@terracemax.com",
         "commit", "-m", "deploy: 云端迁移（Docker + Render）"], cwd=PROJECT, check=False)
    run(["git", "remote", "remove", "origin"], cwd=PROJECT, check=False)
    run(["git", "remote", "add", "origin", url], cwd=PROJECT)
    run(["git", "-c", "http.proxy=", "-c", "https.proxy=",
         "push", "-u", "origin", "main", "--force"], cwd=PROJECT)
    print("代码已推送")


# ---------------------------------------------------------------- 2. Render
def render_owner():
    code, body = http("GET", "https://api.render.com/v1/owners?limit=1", RENDER_KEY)
    if code != 200 or not body:
        raise SystemExit("Render API Key 无效（HTTP %s）：%s" % (code, body))
    return body[0]["owner"]["id"]


def render_service(owner_id, user):
    code, body = http("GET", "https://api.render.com/v1/services?name=%s&limit=20" % SERVICE_NAME, RENDER_KEY)
    if code == 200 and body:
        for item in body:
            svc = item.get("service") or {}
            if svc.get("name") == SERVICE_NAME:
                print("服务已存在：%s" % svc.get("id"))
                return svc
    payload = {
        "type": "web_service",
        "name": SERVICE_NAME,
        "ownerId": owner_id,
        "repo": "https://github.com/%s/%s" % (user, REPO_NAME),
        "branch": "main",
        "autoDeploy": "yes",
        "serviceDetails": {
            "env": "docker",
            "plan": "free",
            "region": "singapore",
            "healthCheckPath": "/healthz",
            "envSpecificDetails": {"dockerfilePath": "./Dockerfile"},
            "envVars": [
                {"key": "AUDIT_NO_BROWSER", "value": "1"},
                {"key": "AUDIT_MAX_PAGES", "value": "12"},
            ],
        },
    }
    code, body = http("POST", "https://api.render.com/v1/services", RENDER_KEY, payload)
    if code not in (200, 201):
        raise SystemExit("建服务失败（HTTP %s）：%s" % (code, body))
    return body.get("service") or body


def wait_deploy(service_id, limit=900):
    t0 = time.time()
    last = None
    while time.time() - t0 < limit:
        code, body = http("GET", "https://api.render.com/v1/services/%s/deploys?limit=1" % service_id, RENDER_KEY)
        if code == 200 and body:
            dep = body[0].get("deploy") or body[0]
            state = dep.get("status")
            if state != last:
                print("  部署状态：%s（%.0fs）" % (state, time.time() - t0), flush=True)
                last = state
            if state == "live":
                return True
            if state in ("build_failed", "update_failed", "canceled", "deactivated"):
                print("  失败详情：%s" % json.dumps(dep.get("commit") or {}, ensure_ascii=False))
                return False
        time.sleep(15)
    return False


def add_domain(service_id):
    code, body = http("POST", "https://api.render.com/v1/services/%s/custom-domains" % service_id,
                      RENDER_KEY, {"name": DOMAIN})
    if code in (200, 201):
        print("已绑定自定义域：%s（等 Render 签发证书 1—3 分钟）" % DOMAIN)
    else:
        print("绑定自定义域返回 HTTP %s：%s（多在控制台点一次即可）" % (code, body))


# ---------------------------------------------------------------- 3. Cloudflare DNS
def cf_zone_id():
    code, body = http("GET", "https://api.cloudflare.com/client/v4/zones?name=%s" % ZONE_NAME, CF_TOKEN)
    if code != 200 or not body.get("result"):
        raise SystemExit("Cloudflare Token 无效或域名不在账号下：%s" % body)
    return body["result"][0]["id"]


def cf_point_seo(onrender_host):
    zid = cf_zone_id()
    code, body = http("GET", "https://api.cloudflare.com/client/v4/zones/%s/dns_records?name=%s" % (zid, DOMAIN), CF_TOKEN)
    recs = body.get("result") or []
    payload = {"type": "CNAME", "name": "seo", "content": onrender_host, "proxied": False, "ttl": 1}
    if recs:
        rid = recs[0]["id"]
        code, body = http("PUT", "https://api.cloudflare.com/client/v4/zones/%s/dns_records/%s" % (zid, rid), CF_TOKEN, payload)
    else:
        code, body = http("POST", "https://api.cloudflare.com/client/v4/zones/%s/dns_records" % zid, CF_TOKEN, payload)
    if code in (200, 201):
        print("DNS 已切：seo.%s CNAME → %s（仅 DNS / 灰云）" % (ZONE_NAME, onrender_host))
    else:
        print("DNS 未改成功（HTTP %s）：%s —— 到 Cloudflare 面板手动改一条 CNAME 即可" % (code, body))


def main():
    if not GH_TOKEN or not RENDER_KEY:
        raise SystemExit("缺少 GH_TOKEN 或 RENDER_API_KEY 环境变量")
    step("1/4 GitHub 账号与仓库")
    user = gh_user()
    print("账号：%s" % user)
    ensure_repo(user)

    step("2/4 推送代码")
    push_code(user)

    step("3/4 创建 Render 服务")
    owner = render_owner()
    svc = render_service(owner, user)
    sid = svc["id"]
    host = svc.get("serviceDetails", {}).get("url") or (svc.get("serviceDetails") or {}).get("url")
    if not host:
        host = "https://%s.onrender.com" % SERVICE_NAME
    print("服务 id：%s，URL：%s" % (sid, host))

    step("4/4 等首次部署")
    ok = wait_deploy(sid)
    print("部署%s" % ("成功" if ok else "未完成（去 dashboard 看日志）"))

    add_domain(sid)

    if CF_TOKEN:
        step("附加：切换 Cloudflare DNS")
        cf_point_seo(host.replace("https://", "").rstrip("/"))

    print("\n完成。自测：\n  curl -s %s/healthz" % host)
    print("防休眠：cd deploy/keepalive && npx wrangler deploy（TARGET 改成 %s）" % host)


if __name__ == "__main__":
    main()
