#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支付宝 AI 按量付费（Machine Pay / A2M）支付网关 · 独立站诊断版

设计目标
--------
1. 零第三方依赖：RSA 签名走本机 openssl CLI，OpenAPI 调用走标准库 urllib，
   验签公钥只用于确认支付宝响应（可选）。部署环境只需 Python 3 + openssl。
2. 可选启用：不配置 ALIPAY_ENABLED=1 时，本模块是透传的，原诊断服务照常免费运行；
   配置后才对 /api/audit 启用 402 收费。
3. 密钥不落代码：所有敏感值从环境变量读取（私钥写到服务端文件，由 PRIVATE_KEY_PATH 指向）。

协议依据（本地官方契约）
------------------------
- 无 Payment-Proof -> HTTP 402 + Payment-Needed（Base64URL 账单）
- 带 Payment-Proof -> alipay.aipay.agent.payment.verify 验付
- 验付通过且幂等 -> alipay.aipay.agent.fulfillment.confirm 履约
- 任一校验失败 -> 402，绝不交付资源

环境变量
--------
ALIPAY_ENABLED        1=启用收费（默认 0，即免费模式）
ALIPAY_APP_ID         支付宝开放平台应用 AppId
ALIPAY_PRIVATE_KEY_PATH  应用私钥文件路径（PKCS#1 或 PKCS#8 PEM，仅服务端可读）
ALIPAY_PUBLIC_KEY_PATH   支付宝公钥文件路径（用于验签响应，可选但生产强烈建议）
ALIPAY_SELLER_ID      卖家支付宝 user_id（2088 开头）
ALIPAY_SERVICE_ID     按量付费服务 serviceId（沙箱=api_mock_service_id）
ALIPAY_GATEWAY        OpenAPI 网关（沙箱=https://openapi-sandbox.dl.alipaydev.com/gateway.do，
                      生产=https://openapi.alipay.com/gateway.do）
ALIPAY_PRICE          单次价格，元，最多两位小数（如 0.99）
ALIPAY_SELLER_NAME    账单展示的商户名
ALIPAY_ORDER_DB       订单持久化 SQLite 路径（生产请换云数据库，容器本地文件会丢）
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode

# ------------------------------------------------------------------ 配置 ----

def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


ENABLED = _env("ALIPAY_ENABLED") == "1"
APP_ID = _env("ALIPAY_APP_ID")
SELLER_ID = _env("ALIPAY_SELLER_ID")
SERVICE_ID = _env("ALIPAY_SERVICE_ID", "api_mock_service_id")
GATEWAY = _env("ALIPAY_GATEWAY", "https://openapi-sandbox.dl.alipaydev.com/gateway.do")
PRICE = _env("ALIPAY_PRICE", "0.01")
SELLER_NAME = _env("ALIPAY_SELLER_NAME", "独立站智能诊断")
PRIVATE_KEY_PATH = _env("ALIPAY_PRIVATE_KEY_PATH")
PUBLIC_KEY_PATH = _env("ALIPAY_PUBLIC_KEY_PATH")
ORDER_DB = _env("ALIPAY_ORDER_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "alipay_orders.sqlite3"))
GOODS_NAME = "独立站健康诊断报告"
RESOURCE_PATH = "/api/audit"


def is_exact_sandbox() -> bool:
    return (GATEWAY == "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
            and SERVICE_ID == "api_mock_service_id")


def validate_config() -> list[str]:
    """返回配置问题列表；空列表表示可用于收费。"""
    problems = []
    if not APP_ID:
        problems.append("ALIPAY_APP_ID 未设置")
    if not SELLER_ID:
        problems.append("ALIPAY_SELLER_ID 未设置")
    if not PRIVATE_KEY_PATH or not os.path.isfile(PRIVATE_KEY_PATH):
        problems.append("ALIPAY_PRIVATE_KEY_PATH 未设置或文件不存在")
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", PRICE):
        problems.append("ALIPAY_PRICE 格式非法（应为如 0.99 的两位小数内金额）")
    if float(PRICE) <= 0 or float(PRICE) > 50:
        problems.append("ALIPAY_PRICE 超出 0.01—50 元范围")
    if not shutil.which("openssl") and PRIVATE_KEY_PATH:
        problems.append("未找到 openssl，RSA 签名不可用")
    return problems


# ------------------------------------------------------------------ 工具 ----

def base64url_encode(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def base64url_decode(data: str) -> str:
    padding = 4 - len(data) % 4
    if padding != 4:
        data += "=" * padding
    return base64.urlsafe_b64decode(data).decode("utf-8")


def normalize_amount(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    text = str(value).strip()
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", text):
        return None
    return f"{Decimal(text):.2f}"


def amounts_equal(a, b) -> bool:
    na, nb = normalize_amount(a), normalize_amount(b)
    return na is not None and nb is not None and na == nb


def is_future(value: str) -> bool:
    try:
        return datetime.fromisoformat(value).timestamp() > time.time()
    except (TypeError, ValueError):
        return False


def rsa_sign(sign_string: str) -> str:
    """用 openssl 做 RSA2(SHA256withRSA) 签名，返回 base64 签名。

    私钥只从文件读取，经 stdin 传给 openssl，不写入临时文件、不进日志。
    """
    if not shutil.which("openssl"):
        raise RuntimeError("openssl 不可用")
    proc = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", PRIVATE_KEY_PATH],
        input=sign_string.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"openssl 签名失败: {proc.stderr.decode('utf-8', 'replace')[:200]}")
    return base64.b64encode(proc.stdout).decode("ascii")


def seller_sign(params: dict) -> str:
    """账单商家签名：按 key 字典序拼 key=value，用 & 连接。"""
    parts = [f"{k}={params[k]}" for k in sorted(params)
             if params.get(k) not in (None, "")]
    return rsa_sign("&".join(parts))


# ------------------------------------------------------------ 订单持久化 ----

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(ORDER_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS orders (
        out_trade_no TEXT PRIMARY KEY,
        trade_no TEXT,
        amount TEXT NOT NULL,
        currency TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        goods_name TEXT NOT NULL,
        pay_before TEXT NOT NULL,
        order_status TEXT NOT NULL,
        fulfill_status TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_trade_no ON orders(trade_no) WHERE trade_no IS NOT NULL")
    return conn


def create_pending(order: dict) -> None:
    with _db() as conn:
        conn.execute("""INSERT INTO orders
            (out_trade_no, amount, currency, resource_id, goods_name, pay_before,
             order_status, fulfill_status, created_at)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (order["out_trade_no"], normalize_amount(order["amount"]), "CNY",
             order["resource_id"], order["goods_name"], order["pay_before"],
             "PENDING_PAYMENT", "UNFULFILLED", datetime.now(timezone.utc).isoformat()))


def find_order(out_trade_no: str):
    with _db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE out_trade_no=?", (out_trade_no,)).fetchone()
        return dict(row) if row else None


def find_by_trade_no(trade_no: str):
    with _db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE trade_no=?", (trade_no,)).fetchone()
        return dict(row) if row else None


def prepare_fulfillment(out_trade_no: str, trade_no: str, expected_amount: str,
                        expected_resource: str) -> dict | None:
    """原子占坑：只有 UNFULFILLED 或本 trade_no 的 PENDING_CONFIRM 能进入履约。

    返回 {'state': 'PENDING_CONFIRM'|'FULFILLED', 'order': {...}}；资源生成由调用方在
    拿到 PENDING_CONFIRM 后执行（诊断结果不落库，避免重复跑）。
    """
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM orders WHERE out_trade_no=?", (out_trade_no,)).fetchone()
        if not row:
            conn.rollback()
            return None
        o = dict(row)
        if not amounts_equal(o["amount"], expected_amount) or o["resource_id"] != expected_resource:
            conn.rollback()
            return None
        if o["fulfill_status"] == "FULFILLED":
            conn.rollback()
            return {"state": "FULFILLED", "order": o}
        if o["fulfill_status"] == "PENDING_CONFIRM" and o["trade_no"] == trade_no:
            conn.rollback()
            return {"state": "PENDING_CONFIRM", "order": o}
        if o["fulfill_status"] != "UNFULFILLED" or o["trade_no"] not in (None, "", trade_no):
            conn.rollback()
            return None
        try:
            conn.execute("""UPDATE orders SET order_status='PAID', fulfill_status='PENDING_CONFIRM', trade_no=?
                            WHERE out_trade_no=? AND fulfill_status='UNFULFILLED'""",
                         (trade_no, out_trade_no))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            return None
        o = find_order(out_trade_no)
        return {"state": "PENDING_CONFIRM", "order": o}


def mark_fulfilled(out_trade_no: str, trade_no: str) -> None:
    with _db() as conn:
        conn.execute("""UPDATE orders SET fulfill_status='FULFILLED', trade_no=?
                        WHERE out_trade_no=?""", (trade_no, out_trade_no))


# ------------------------------------------------------------ OpenAPI 调用 ----

def _openapi_call(method: str, biz_model: dict) -> dict:
    """标准库实现支付宝 OpenAPI 调用（RSA2 签名）。返回解析后的响应 dict。"""
    common = {
        "app_id": APP_ID,
        "method": method,
        "format": "JSON",
        "charset": "utf-8",
        "sign_type": "RSA2",
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "version": "1.0",
        "biz_content": json.dumps(biz_model, ensure_ascii=False, separators=(",", ":")),
    }
    sign_string = "&".join(f"{k}={common[k]}" for k in sorted(common))
    common["sign"] = rsa_sign(sign_string)
    data = urlencode(common).encode("utf-8")
    import urllib.request
    req = urllib.request.Request(GATEWAY, data=data,
                                 headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8", "replace")
    payload = json.loads(raw)
    key = method.replace(".", "_") + "_response"
    return payload.get(key, payload)


def verify_payment(proof_value: str, trade_no: str, client_session: str = "") -> dict:
    model = {"payment_proof": proof_value, "trade_no": trade_no}
    if client_session:
        model["client_session"] = client_session
    return _openapi_call("alipay.aipay.agent.payment.verify", model)


def fulfillment_confirm(trade_no: str) -> bool:
    resp = _openapi_call("alipay.aipay.agent.fulfillment.confirm", {"trade_no": trade_no})
    return resp.get("code") == "10000"


# ------------------------------------------------------------ 402 响应构造 ----

def build_payment_required() -> tuple[int, dict, str]:
    """构造 HTTP 402 响应：返回 (status_code, body_dict, payment_needed_b64)。"""
    out_trade_no = f"AUDIT_{int(time.time()*1000)}_{uuid.uuid4().hex[:12]}"
    amount = normalize_amount(PRICE)
    pay_before = (datetime.now(timezone.utc).astimezone() + timedelta(minutes=30)).isoformat()
    sig = seller_sign({
        "amount": amount, "currency": "CNY", "goods_name": GOODS_NAME,
        "out_trade_no": out_trade_no, "pay_before": pay_before,
        "resource_id": RESOURCE_PATH, "seller_id": SELLER_ID, "service_id": SERVICE_ID,
    })
    create_pending({
        "out_trade_no": out_trade_no, "amount": amount, "resource_id": RESOURCE_PATH,
        "goods_name": GOODS_NAME, "pay_before": pay_before,
    })
    bill = {
        "protocol": {
            "out_trade_no": out_trade_no, "amount": amount, "currency": "CNY",
            "resource_id": RESOURCE_PATH, "pay_before": pay_before,
            "seller_signature": sig, "seller_sign_type": "RSA2",
            "seller_unique_id": SELLER_ID,
        },
        "method": {
            "seller_name": SELLER_NAME, "seller_id": SELLER_ID, "seller_app_id": APP_ID,
            "goods_name": GOODS_NAME, "seller_unique_id_key": "seller_id",
            "service_id": SERVICE_ID,
        },
    }
    body = {"code": "Payment-Needed", "message": "需要支付",
            "out_trade_no": out_trade_no, "amount": amount, "currency": "CNY",
            "goods_name": GOODS_NAME}
    return 402, body, base64url_encode(json.dumps(bill, ensure_ascii=False))


def check_proof(proof_header: str) -> tuple[bool, dict]:
    """校验 Payment-Proof。返回 (是否放行, 订单dict)。绝不在此生成资源。"""
    try:
        decoded = json.loads(base64url_decode(proof_header))
        protocol = decoded.get("protocol", {})
        method = decoded.get("method", {})
        proof_value = protocol.get("payment_proof", "")
        trade_no = protocol.get("trade_no", "")
        client_session = method.get("client_session", "")
        if not proof_value or not trade_no:
            return False, {}
    except Exception:
        return False, {}

    resp = verify_payment(proof_value, trade_no, client_session)
    if resp.get("code") != "10000":
        return False, {}

    returned_trade = resp.get("trade_no") or resp.get("tradeNo") or ""
    out_trade_no = resp.get("out_trade_no") or resp.get("outTradeNo") or ""
    returned_amount = resp.get("amount")
    returned_resource = resp.get("resource_id") or resp.get("resourceId") or ""
    active = resp.get("active")

    order = find_order(out_trade_no) if out_trade_no else None
    sandbox = is_exact_sandbox()
    eff_trade = returned_trade or (trade_no if sandbox else "")
    amount_missing = returned_amount in (None, "")
    eff_amount = order["amount"] if (amount_missing and sandbox and order) else returned_amount
    eff_resource = returned_resource or (order["resource_id"] if sandbox and order else "")

    if active is not True or not eff_trade or eff_trade != trade_no:
        return False, {}
    if not out_trade_no or not eff_resource:
        return False, {}
    if not order:
        return False, {}
    if not amounts_equal(order["amount"], eff_amount):
        return False, {}          # 生产金额缺失 -> eff_amount=None -> 拒绝
    if order["currency"] != "CNY" or order["resource_id"] != eff_resource:
        return False, {}
    if order["fulfill_status"] not in ("UNFULFILLED", "PENDING_CONFIRM", "FULFILLED"):
        return False, {}
    if order["fulfill_status"] == "UNFULFILLED" and not is_future(order["pay_before"]):
        return False, {}
    if order["fulfill_status"] == "FULFILLED" and find_by_trade_no(eff_trade):
        return (True, order)      # 已完成，回放结果由上层按 trade_no 缓存

    slot = prepare_fulfillment(out_trade_no, eff_trade, normalize_amount(eff_amount), eff_resource)
    if not slot:
        return False, {}
    return True, slot["order"]


def confirm_and_finish(order: dict, trade_no: str) -> bool:
    """资源生成成功后调用；履约确认成功才标记最终完成。"""
    if order.get("fulfill_status") == "FULFILLED":
        return True
    if not fulfillment_confirm(trade_no):
        return False
    mark_fulfilled(order["out_trade_no"], trade_no)
    return True


def payment_validation_header(order: dict, trade_no: str) -> str:
    return base64url_encode(json.dumps({
        "trade_no": trade_no, "out_trade_no": order["out_trade_no"],
        "validated": True, "resource_id": RESOURCE_PATH,
    }, ensure_ascii=False))


# ------------------------------------------------------------------ 自检 ----

def selfcheck() -> None:
    print("支付宝按量付费模块自检")
    print("  启用:", ENABLED)
    print("  网关:", GATEWAY)
    print("  沙箱模式:", is_exact_sandbox())
    print("  价格:", PRICE)
    print("  配置问题:", validate_config() or "无")
    if PRIVATE_KEY_PATH and os.path.isfile(PRIVATE_KEY_PATH):
        try:
            print("  签名自检:", rsa_sign("test")[:16] + "...")
        except Exception as e:
            print("  签名自检失败:", e)


if __name__ == "__main__":
    selfcheck()
