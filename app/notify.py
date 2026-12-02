"""邮件、钉钉、飞书、企业微信告警。"""

import base64
import hashlib
import hmac
import json
import smtplib
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

from app import db


def _post_json(url, payload, timeout=12):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _dingtalk_url(webhook, secret):
    if not secret:
        return webhook
    stamp = str(int(time.time() * 1000))
    string_to_sign = f"{stamp}\n{secret}".encode("utf-8")
    sign = urllib.parse.quote_plus(base64.b64encode(hmac.new(secret.encode("utf-8"), string_to_sign, hashlib.sha256).digest()))
    joiner = "&" if "?" in webhook else "?"
    return f"{webhook}{joiner}timestamp={stamp}&sign={sign}"


def send_channels(text, channels=None):
    cfg = db.setting("notify", {}) or {}
    errors = []
    targets = channels or ["email", "dingtalk", "feishu", "wecom"]
    if "dingtalk" in targets and (cfg.get("dingtalk") or {}).get("webhook"):
        try:
            item = cfg["dingtalk"]
            _post_json(_dingtalk_url(item["webhook"], item.get("secret") or ""), {"msgtype": "text", "text": {"content": text}})
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            errors.append(f"钉钉：{exc}")
    if "feishu" in targets and (cfg.get("feishu") or {}).get("webhook"):
        try:
            _post_json(cfg["feishu"]["webhook"], {"msg_type": "text", "content": {"text": text}})
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            errors.append(f"飞书：{exc}")
    if "wecom" in targets and (cfg.get("wecom") or {}).get("webhook"):
        try:
            _post_json(cfg["wecom"]["webhook"], {"msgtype": "text", "text": {"content": text}})
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            errors.append(f"企业微信：{exc}")
    if "email" in targets and (cfg.get("email") or {}).get("host") and (cfg.get("email") or {}).get("mail_to"):
        try:
            _send_mail(cfg["email"], text)
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            errors.append(f"邮件：{exc}")
    return errors


def _send_mail(email, text):
    msg = EmailMessage()
    msg["Subject"] = "ScriptTask 通知"
    msg["From"] = email.get("mail_from") or email.get("user")
    msg["To"] = email.get("mail_to")
    msg.set_content(text)
    host = email.get("host")
    port = int(email.get("port") or 465)
    if email.get("ssl", True):
        with smtplib.SMTP_SSL(host, port, timeout=15) as client:
            if email.get("user"):
                client.login(email["user"], email.get("password") or "")
            client.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as client:
            client.ehlo()
            try:
                client.starttls()
            except smtplib.SMTPException:
                pass
            if email.get("user"):
                client.login(email["user"], email.get("password") or "")
            client.send_message(msg)


def notify_run(task_name, status, error, trigger):
    cfg = db.setting("notify", {}) or {}
    if status == "success" and not cfg.get("on_success"):
        return
    if status != "success" and not cfg.get("on_failure"):
        return
    label = "成功" if status == "success" else "失败"
    text = f"ScriptTask 任务{label}\n名称：{task_name}\n触发：{trigger}\n状态：{status}"
    if error:
        text += f"\n错误：{error[:500]}"

    def work():
        send_channels(text)

    threading.Thread(target=work, daemon=True).start()
