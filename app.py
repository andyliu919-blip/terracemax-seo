#!/usr/bin/env python3
"""跨境独立站智能诊断 · Web 服务

纯标准库实现，无需安装依赖。
本地运行：python app.py  → http://127.0.0.1:8080
"""

import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import webbrowser
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "scripts")
sys.path.insert(0, SCRIPTS)

import audit_v2  # noqa: E402
import report_v2  # noqa: E402
import paywall  # noqa: E402  支付网关（ALIPAY_ENABLED=1 时启用 402 收费，否则免费透传）

PORT = int(os.environ.get("PORT", "8080"))
# 云端容器里没有 Edge，浏览器层指标一律跳过（AUDIT_NO_BROWSER=1 时强制快速模式）
NO_BROWSER = os.environ.get("AUDIT_NO_BROWSER", "0") == "1"
MAX_PAGES = int(os.environ.get("AUDIT_MAX_PAGES", "12"))
# 同一时刻只允许一个诊断任务，避免并发把 CPU 打满
_lock = threading.Lock()

# 异步任务表：job_id -> {status, resp, error, t}
_jobs = {}
_jobs_lock = threading.Lock()
JOB_TTL = 3600


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=HERE, **kwargs)

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            self._json({"ok": True, "no_browser": NO_BROWSER, "max_pages": MAX_PAGES,
                        "ts": int(time.time())})
        elif parsed.path == "/api/config":
            # 前端据此决定「快速模式」复选框的默认值（云端默认勾上）
            self._json({"default_fast": NO_BROWSER, "no_browser": NO_BROWSER})
        elif parsed.path == "/api/audit":
            qs = parse_qs(parsed.query)
            if qs.get("job"):
                self._job_status(qs["job"][0])
            else:
                self._audit(qs)
        else:
            super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/api/audit":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._json({"error": "请求格式错误"}, 400)
            return
        self._audit({"url": [payload.get("url", "")],
                     "fast": ["1" if payload.get("fast") else "0"],
                     "async": ["1" if payload.get("async") else "0"]})

    def _json(self, obj, code=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _job_status(self, jid):
        with _jobs_lock:
            job = _jobs.get(jid)
        if not job:
            self._json({"error": "任务不存在或已过期"}, 404)
            return
        out = {"job_id": jid, "status": job["status"], "elapsed": int(time.time() - job["t0"])}
        if job["status"] == "done":
            out.update(job["resp"])
        elif job["status"] == "error":
            out["error"] = job["error"]
        self._json(out, 200)

    def _spawn_job(self, url, no_browser):
        jid = "%s" % os.urandom(8).hex()
        job = {"status": "queued", "resp": None, "error": None, "t0": time.time()}
        with _jobs_lock:
            _jobs[jid] = job
            # 顺手清理过期任务
            for k in [k for k, v in _jobs.items() if time.time() - v["t0"] > JOB_TTL]:
                _jobs.pop(k, None)

        def worker():
            job["status"] = "running"
            try:
                resp = run_audit_job(url, no_browser)
                job["resp"] = resp
                job["status"] = "done"
            except Exception as exc:
                job["error"] = "诊断失败：%s: %s" % (type(exc).__name__, exc)
                job["status"] = "error"

        threading.Thread(target=worker, daemon=True).start()
        return jid

    def _audit(self, qs):
        url = (qs.get("url") or [""])[0].strip()
        no_browser = (qs.get("fast") or ["0"])[0] == "1" or NO_BROWSER
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        # ---- 异步分支：立即返回 job_id，前端轮询，避开 Cloudflare 100 秒超时 ----
        want_async = (qs.get("async") or ["0"])[0] == "1"
        if want_async and not paywall.ENABLED:
            if not url or url in ("https://", "http://"):
                self._json({"error": "请输入要诊断的网址"}, 400)
                return
            jid = self._spawn_job(url, no_browser)
            self._json({"job_id": jid, "status": "queued"}, 202)
            return

        # ---- 支付网关：ALIPAY_ENABLED=1 时走 402 三段式 ----
        trade_no = ""
        paid_order = None
        if paywall.ENABLED:
            problems = paywall.validate_config()
            if problems:
                self._json({"error": "支付配置不完整：" + "；".join(problems)}, 500)
                return
            proof = self.headers.get("Payment-Proof", "")
            if not proof.strip():
                code, body, needed = paywall.build_payment_required()
                self._json(body, code, {"Payment-Needed": needed})
                return
            ok, paid_order = paywall.check_proof(proof)
            if not ok:
                code, body, needed = paywall.build_payment_required()
                self._json(body, code, {"Payment-Needed": needed})
                return
            trade_no = paid_order.get("trade_no", "")

        if not _lock.acquire(blocking=False):
            self._json({"error": "已有诊断任务运行中，请稍后再试。"}, 429)
            return

        try:
            resp_obj = _compute(url, no_browser)
            extra = {}
            if paywall.ENABLED and paid_order is not None:
                if not paywall.confirm_and_finish(paid_order, trade_no):
                    self._json({"code": "FULFILLMENT_CONFIRM_FAILED",
                                "message": "报告已生成但履约确认失败，请用同一 Payment-Proof 重试"}, 502)
                    return
                extra["Payment-Validation"] = paywall.payment_validation_header(paid_order, trade_no)
            self._json(resp_obj, 200, extra)
        except Exception as exc:
            self._json({"error": f"诊断失败：{type(exc).__name__}: {exc}"}, 500)
        finally:
            _lock.release()


def _compute(url, no_browser):
    """执行一次完整诊断并返回前端需要的 JSON 对象（调用方必须已持有 _lock）。"""
    class Opts:
        timeout = 15
        wait = 1.5
        no_browser = False
        max_pages = MAX_PAGES
        old_brand = []
        lang = "en"

    opts = Opts()
    opts.no_browser = no_browser
    result = audit_v2.run(url, opts)

    # 首页抓不到就别出报告：429/403 多半是目标站限流或反爬，
    # 硬出一份 0 分报告会误导客户，也会被当成数据错误。
    st = result.get("home_status") or 0
    if st == 0 or st >= 400:
        detail = result.get("home_error") or ""
        if st in (403, 429, 503):
            raise RuntimeError(
                "目标站点拒绝了诊断请求（HTTP %d），通常是限流或反爬。"
                "请 1—2 分钟后再试；若持续如此，说明该站对数据中心 IP 做了拦截。%s"
                % (st, ("（%s）" % detail) if detail else ""))
        raise RuntimeError("目标站点无法访问（%s）%s"
                           % (("HTTP %d" % st) if st else "连接失败",
                              ("：" + detail) if detail else ""))
    fd, tmp = tempfile.mkstemp(suffix=".html")
    os.close(fd)
    try:
        report_v2.render(result, tmp)
        with open(tmp, "r", encoding="utf-8") as f:
            html = f.read()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return {
        "html": html,
        "b2c": result["b2c"]["total"],
        "b2b": result["b2b"]["total"],
        "grade_b2c": result["b2c"]["grade"],
        "grade_b2b": result["b2b"]["grade"],
        "checks": len(result["checks"]),
    }


def run_audit_job(url, no_browser):
    """异步任务入口：阻塞等待锁（最长 30 分钟）后执行诊断。"""
    if not _lock.acquire(blocking=True, timeout=1800):
        raise RuntimeError("等待诊断锁超时")
    try:
        return _compute(url, no_browser)
    finally:
        _lock.release()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    os.chdir(HERE)
    # 云端重启时旧进程可能仍占用端口：等待其释放后再绑定，避免直接崩溃
    httpd = None
    deadline = time.time() + 45
    while time.time() < deadline:
        try:
            httpd = Server(("0.0.0.0", PORT), Handler)
            break
        except OSError as exc:
            sys.stderr.write(f"端口 {PORT} 暂不可用（{exc}），等待旧服务释放…\n")
            time.sleep(2)
    if httpd is None:
        raise RuntimeError(f"端口 {PORT} 在 45 秒内未能绑定")
    with httpd:
        print(f"跨境独立站智能诊断已启动：http://127.0.0.1:{PORT}", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
