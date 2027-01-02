# -*- coding: utf-8 -*-
"""通过 QQ 官方机器人网关事件捕获 group_openid（@机器人 即可）。"""
from . import transport
import asyncio
import json
import threading
import time

from .logutil import get_logger
from .qq import API, QQError, TransientError, http_json

INTENTS = 33554432  # GROUP_AND_C2C_EVENT


class GroupCapture:
    """在后台线程里维持网关连接；回调都在该线程触发，UI 层负责转回主线程。"""

    def __init__(self, appid, secret, on_group=None, on_status=None, logger=None,
                 passive_reply=True):
        self.appid = str(appid)
        self.secret = secret
        self.on_group = on_group
        self.on_status = on_status
        self.log = logger or get_logger("bilinotify.capture")
        self.passive_reply = passive_reply
        self._stop = threading.Event()
        self._thread = None
        self._loop = None
        self._ws = None

    def is_running(self):
        return bool(self._thread and self._thread.is_alive())

    def start(self):
        if self.is_running():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._thread_main, name="group-capture", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        loop = self._loop
        ws = self._ws
        if loop is not None:
            try:
                async def _close():
                    if ws is not None:
                        try:
                            await ws.close()
                        except Exception:
                            pass
                loop.call_soon_threadsafe(lambda: asyncio.create_task(_close()))
            except Exception:
                pass

    def _status(self, s):
        self.log.info("capture: %s", s)
        if self.on_status:
            try:
                self.on_status(s)
            except Exception:
                pass

    def _emit(self, ev):
        if self.on_group:
            try:
                self.on_group(ev)
            except Exception:
                self.log.exception("on_group 回调失败")

    def _thread_main(self):
        try:
            asyncio.run(self._main())
        except Exception as e:
            self.log.exception("capture thread error")
            self._status("监听线程异常：%s" % e)
        finally:
            self._loop = None
            self._ws = None

    def _get_token(self):
        return http_json("https://bots.qq.com/app/getAppAccessToken", "POST",
                         {"appId": self.appid, "clientSecret": self.secret}, timeout=20).get("access_token")

    async def _main(self):
        try:
            import websockets
        except Exception as e:
            self._status("缺少 websockets 组件：%s" % e)
            return
        while not self._stop.is_set():
            try:
                self._status("正在连接 QQ 网关…")
                token = await asyncio.to_thread(self._get_token)
                if not token:
                    raise QQError("获取 access_token 失败")
                gw_obj = await asyncio.to_thread(http_json, API + "/gateway", "GET", None, token, self.appid, 20)
                gw = gw_obj.get("url")
                if not gw:
                    raise QQError("网关地址为空：%r" % (gw_obj,))
                async with websockets.connect(gw, proxy=None if transport.direct else True, max_size=None, ping_interval=20,
                                              ping_timeout=20, close_timeout=5) as ws:
                    self._ws = ws
                    self._loop = asyncio.get_running_loop()
                    hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                    interval = max(1.0, float(((hello.get("d") or {}).get("heartbeat_interval") or 40000)) / 1000.0)
                    await ws.send(json.dumps({
                        "op": 2,
                        "d": {"token": "QQBot " + token, "intents": INTENTS,
                              "shard": [0, 1], "properties": {}},
                    }))
                    self._status("已连接，等待私聊或群消息…")
                    last_s = None
                    hb_stop = asyncio.Event()

                    async def heartbeat():
                        while not hb_stop.is_set() and not self._stop.is_set():
                            await asyncio.sleep(interval)
                            if hb_stop.is_set():
                                break
                            try:
                                await ws.send(json.dumps({"op": 1, "d": last_s}))
                            except Exception:
                                break

                    hb = asyncio.create_task(heartbeat())
                    try:
                        while not self._stop.is_set():
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            except asyncio.TimeoutError:
                                continue
                            ev = json.loads(raw)
                            if not isinstance(ev, dict):
                                continue
                            if ev.get("s"):
                                last_s = ev["s"]
                            op = ev.get("op")
                            t = ev.get("t")
                            d = ev.get("d") or {}
                            if op == 0:
                                if t == "READY":
                                    user = d.get("user") or {}
                                    self._status("已就绪：%s" % (user.get("username") or self.appid))
                                    continue
                                if t == "C2C_MESSAGE_CREATE":
                                    uid = (d.get("author") or {}).get("user_openid")
                                    if uid:
                                        self._emit({"openid": "c2c:" + uid, "event": "个人私聊",
                                                    "content": str(d.get("content") or "")[:40],
                                                    "time": time.strftime("%Y-%m-%d %H:%M:%S")})
                                    continue
                                go = d.get("group_openid")
                                if go:
                                    ev_item = {
                                        "openid": go,
                                        "event": t or "",
                                        "content": d.get("content") or "",
                                        "author": (d.get("author") or {}).get("member_openid") or "",
                                        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    }
                                    self.log.info("捕获群 openid：%s（事件 %s）", go, t)
                                    self._emit(ev_item)
                                    if self.passive_reply and t == "GROUP_AT_MESSAGE_CREATE" and d.get("id"):
                                        try:
                                            await asyncio.to_thread(
                                                http_json, API + "/v2/groups/" + go + "/messages", "POST",
                                                {"content": "已收到，群 group_openid：\n" + go,
                                                 "msg_type": 0, "msg_id": d.get("id"), "msg_seq": 1},
                                                token, self.appid, 20)
                                            self.log.info("已给群 %s 发送被动回复", go)
                                        except Exception as e:
                                            self.log.warning("被动回复失败：%s", e)
                                else:
                                    self.log.debug("事件 %s 不含 group_openid", t)
                            elif op in (7, 9):
                                self.log.warning("QQ 网关要求重连（op=%s）", op)
                                break
                    finally:
                        hb_stop.set()
                        hb.cancel()
                        self._ws = None
            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._stop.is_set():
                    self._status("连接中断：%s" % e)
                    self.log.warning("capture loop: %s", e)
            if not self._stop.is_set():
                for _ in range(50):
                    if self._stop.is_set():
                        break
                    await asyncio.sleep(0.1)
        self._status("已停止监听")
