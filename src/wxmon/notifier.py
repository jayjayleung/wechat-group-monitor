"""告警通道：飞书 / 企业微信 / 钉钉 / Telegram / Server酱 / 通用 Webhook。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import urllib.parse
from typing import Any

import requests

from .models import MemberEvent, LEAVE, KICK, SELF_LEAVE, JOIN, RECALL

log = logging.getLogger("wxmon.notify")

ACTION_LABEL = {
    LEAVE: "主动退群",
    KICK: "被移出群聊",
    SELF_LEAVE: "机器人所在群已退出",
    JOIN: "加入群聊",
    RECALL: "撤回消息",
}
ACTION_ICON = {LEAVE: "🚪", KICK: "👢", SELF_LEAVE: "⚠️", JOIN: "✅", RECALL: "↩"}


def format_text(ev: MemberEvent) -> str:
    icon = ACTION_ICON.get(ev.action, "ℹ️")
    label = ACTION_LABEL.get(ev.action, ev.action)
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev.ts))
    # ts_exact=0：时间是程序检测到的时刻，不是事件真实发生时间。
    # 微信 4.x 不保存「退出了群聊」系统消息，只能靠成员比对发现，
    # 真实时间不可知。推送里加 ≈ 前缀和备注，免得误读成精确到秒。
    approx = not bool(getattr(ev, "ts_exact", 1))
    when_disp = f"≈{when}" if approx else when
    if ev.action == RECALL:
        lines = [
            f"{icon} 【{label}】",
            f"群聊：{ev.room_name}",
            f"成员：{ev.name}" + (f"（{ev.wxid}）" if ev.wxid else ""),
            f"原文：{ev.raw or '（未能捕获）'}",
            f"时间：{when_disp}",
        ]
        return "\n".join(lines)
    lines = [
        f"{icon} 【{label}】",
        f"群聊：{ev.room_name}",
        f"成员：{ev.name}" + (f"（{ev.wxid}）" if ev.wxid else "（未绑定 wxid）"),
    ]
    if ev.operator and ev.operator not in ("你", ev.name):
        lines.append(f"操作人：{ev.operator}")
    lines.append(f"时间：{when_disp}")
    if approx:
        src = {"poll": "轮询", "startup": "启动补报"}.get(ev.source, ev.source)
        lines.append(f"注：{src}检测时间，非实际发生时间（微信未保存退群系统消息）")
    return "\n".join(lines)


class Notifier:
    def __init__(self, cfg):
        self.cfg = cfg
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "wxmon/1.0"})

    def send(self, ev: MemberEvent) -> None:
        text = format_text(ev)
        at_all = self.cfg.at_all_on_kick and ev.action == KICK
        for ch in self.cfg.channels:
            kind = (ch.get("type") or "").lower()
            try:
                fn = getattr(self, f"_send_{kind}", None)
                if fn is None:
                    log.warning("未知通道类型: %s", kind)
                    continue
                self._with_retry(fn, ch, text, ev, at_all)
            except Exception as e:  # 单通道失败不影响其它通道
                log.error("通道 %s 发送失败: %s", kind, e)

    def _with_retry(self, fn, ch, text, ev, at_all):
        last = None
        for attempt in range(self.cfg.retries + 1):
            try:
                fn(ch, text, ev, at_all)
                return
            except Exception as e:
                last = e
                if attempt < self.cfg.retries:
                    time.sleep(1.5 * (attempt + 1))
        raise last  # type: ignore[misc]

    def _post(self, url: str, payload: dict, ch: dict) -> dict:
        r = self.session.post(url, json=payload, timeout=ch.get("timeout", self.cfg.timeout))
        r.raise_for_status()
        try:
            return r.json()
        except ValueError:
            return {"raw": r.text[:500]}

    # ---------------- 飞书自定义机器人 ----------------
    def _send_feishu(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        url = ch.get("webhook") or ""
        if not url:
            raise ValueError("feishu: webhook 为空")
        payload: dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": text + ("\n<at user_id=\"all\">所有人</at>" if at_all else "")},
        }
        secret = ch.get("secret") or ""
        if secret:
            ts = str(int(time.time()))
            string_to_sign = f"{ts}\n{secret}"
            digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
            payload["timestamp"] = ts
            payload["sign"] = base64.b64encode(digest).decode("utf-8")
        resp = self._post(url, payload, ch)
        if resp.get("code") not in (0, None) and resp.get("StatusCode") not in (0, None):
            raise RuntimeError(f"feishu 返回异常: {resp}")

    # ---------------- 企业微信群机器人 ----------------
    def _send_wecom(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        url = ch.get("webhook") or ""
        if not url:
            raise ValueError("wecom: webhook 为空")
        content = text + ("\n@all" if at_all else "")
        resp = self._post(url, {"msgtype": "text", "text": {"content": content}}, ch)
        if resp.get("errcode") not in (0, None):
            raise RuntimeError(f"wecom 返回异常: {resp}")

    # ---------------- 钉钉自定义机器人 ----------------
    def _send_dingtalk(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        url = ch.get("webhook") or ""
        if not url:
            raise ValueError("dingtalk: webhook 为空")
        secret = ch.get("secret") or ""
        if secret:
            ts = str(round(time.time() * 1000))
            string_to_sign = f"{ts}\n{secret}"
            digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
            sign = urllib.parse.quote_plus(base64.b64encode(digest))
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}timestamp={ts}&sign={sign}"
        payload: dict[str, Any] = {
            "msgtype": "text",
            "text": {"content": text},
            "at": {"isAtAll": bool(at_all)},
        }
        resp = self._post(url, payload, ch)
        if resp.get("errcode") not in (0, None):
            raise RuntimeError(f"dingtalk 返回异常: {resp}")

    # ---------------- Telegram ----------------
    def _send_telegram(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        token = ch.get("bot_token") or ""
        chat_id = ch.get("chat_id") or ""
        if not token or not chat_id:
            raise ValueError("telegram: bot_token / chat_id 缺失")
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if at_all:
            payload["text"] = text + "\n@all"
        resp = self._post(url, payload, ch)
        if not resp.get("ok", False):
            raise RuntimeError(f"telegram 返回异常: {resp}")

    # ---------------- Server酱 ----------------
    def _send_serverchan(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        key = ch.get("sendkey") or ""
        if not key:
            raise ValueError("serverchan: sendkey 缺失")
        url = f"https://sctapi.ftqq.com/{key}.send"
        title = f"{ACTION_LABEL.get(ev.action, ev.action)} - {ev.name} @ {ev.room_name}"
        r = self.session.post(url, data={"title": title[:60], "desp": text},
                              timeout=ch.get("timeout", self.cfg.timeout))
        r.raise_for_status()
        data = r.json()
        if data.get("code") not in (0, None):
            raise RuntimeError(f"serverchan 返回异常: {data}")

    # ---------------- 通用 Webhook ----------------
    def _send_webhook(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        url = ch.get("url") or ch.get("webhook") or ""
        if not url:
            raise ValueError("webhook: url 为空")
        payload = {
            "text": text,
            "event": ev.to_dict(),
            "at_all": bool(at_all),
        }
        headers = dict(ch.get("headers") or {})
        r = self.session.post(url, json=payload, headers=headers,
                              timeout=ch.get("timeout", self.cfg.timeout))
        r.raise_for_status()

    # ---------------- 控制台（调试用） ----------------
    def _send_console(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        print("\n" + "=" * 56)
        print(text)
        print("=" * 56)

    # ---------------- 文件追加 ----------------
    def _send_file(self, ch: dict, text: str, ev: MemberEvent, at_all: bool) -> None:
        path = ch.get("path") or "events.log"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"text": text, **ev.to_dict()}, ensure_ascii=False) + "\n")
