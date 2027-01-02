# -*- coding: utf-8 -*-
"""多房间 / 多机器人通知引擎（纯 Python，可在无 Qt 环境下测试）。

每个直播间独立保存状态：live_status / started_at / dynamics 基线 / pending。
调度线程只负责按间隔把任务交给守护线程；同一房间同一类任务不重叠。
"""
from . import transport
import copy
import io
import os
import shutil
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

from .jobs import Workers, Superseded, checkpoint, scope
from . import bilibili, browser as browser_mod, screenshot as shot_mod
from .bilibili import (BiliDynamicClient, BiliRisk, dynamic_text, fmt_duration,
                       BiliFeedError, id_key, is_live_rcmd, is_video_dynamic,
                       parse_dynamic, video_text)
from .logutil import get_logger
from .models import (active_rooms, bot_by_id, effective_at_all, group_by_id, room_by_id,
                     room_state, target_groups, close_enabled)
from .qq import QQClient, QQHTTPError, TransientError, retry_qq
from .textsafe import escape_markdown, safe_format, strip_at_all, normal_size, has_bold, plain_caption

PENDING_MAX_AGE = 300
PENDING_MAX_ATTEMPTS = 30
AT_ALL_TAG = "<qqbot-at-everyone />"
AT_ALL_TZ = timezone(timedelta(hours=8))


class NotificationEngine:
    def __init__(self, store, room_fetcher=None, dynamic_factory=None,
                 browser_resolver=None, logger=None):
        self.store = store
        self.log = logger or get_logger("bilinotify.engine")
        self._room_fetcher = room_fetcher or self._fetch_live
        self._profiles = {}
        self._workers = {"live": Workers("live", 8), "dynamic": Workers("dynamic", 4)}
        self._health = {}
        self._bot_health = {}
        self._image_cache = threading.local()
        self._last_summary = {}
        self._bot_failures = {}
        self._dynamic_factory = dynamic_factory
        self._browser_resolver = browser_resolver or (
            lambda settings: browser_mod.resolve_browser(settings.get("browser") or {}))
        self._lock = threading.RLock()
        self._state_lock = store._lock
        self._flushing = set()
        self._at_all_reserved = set()
        self._at_owners = {}
        self.config = copy.deepcopy(store.config)
        self._clients = {}
        self._dyn_clients = {}
        self._dyn_backoff = {}
        self._next_live = {}
        self._next_dyn = {}
        self._running = set()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._scheduler = None
        self._gen = 0
        self._build_clients()
        self.offline = False

    # ------------------------------------------------------------ 生命周期
    def _make_client(self, bot, cfg):
        if not bot or not bot.get("enabled", True):
            return None
        try:
            secret = self.store.bot_secret(bot)
            if not secret:
                raise ValueError("密钥为空")
            self._bot_failures.pop(bot["id"], None)
            self._bot_health[bot["id"]] = "未验证"
            return QQClient(bot.get("id") or "bot", bot.get("appid"), secret, logger=self.log)
        except Exception as e:
            self._bot_health[bot["id"]] = "密钥不可用"
            self.log.error("初始化机器人「%s」失败：%s", bot.get("name") or bot.get("id"), e)
            return None

    def _build_clients(self, cfg=None):
        cfg = cfg or self.config
        clients = {}
        for b in cfg.get("bots", []):
            c = self._make_client(b, cfg)
            if c is not None:
                clients[b["id"]] = c
        with self._lock:
            self._clients = clients

    def start(self):
        with self._lock:
            if self._scheduler and self._scheduler.is_alive():
                return
            self._gen += 1
            gen = self._gen
            stop = threading.Event()
            self._stop = stop
            self._next_live = {}
            self._next_dyn = {}
            self._scheduler = threading.Thread(target=self._scheduler_loop, args=(stop, gen),
                                               name="notify-scheduler", daemon=True)
            self._scheduler.start()
        self.log.info("通知引擎已启动")

    def stop(self):
        with self._lock:
            self._gen += 1
            self._stop.set()
            self._wake.set()
            sched = self._scheduler
        if sched:
            sched.join(timeout=2)
        self.log.info("通知引擎已停止")

    def is_running(self):
        with self._lock:
            return bool(self._scheduler and self._scheduler.is_alive())

    def reload(self):
        """保留未改变的账号、动态客户端、退避和到期时间。"""
        with self._lock:
            old = self.config
            cfg = self.store.config_copy() if hasattr(self.store, "config_copy") else copy.deepcopy(self.store.config)
            self.config = cfg
            clients = {}
            for bot in cfg["bots"]:
                bid = bot["id"]
                if not bot.get("enabled", True):
                    continue
                prior = bot_by_id(old, bid) or {}
                same = all(prior.get(k) == bot.get(k) for k in ("appid", "secret_dpapi"))
                client = self._clients.get(bid) if same else None
                client = client or self._make_client(bot, cfg)
                if client:
                    clients[bid] = client
            self._clients = clients
            for bid, failures in self._bot_failures.items():
                failures.intersection_update(g.get("openid") for g in cfg["groups"]
                                             if g["bot_id"] == bid and g.get("enabled", True))
                if not failures and self._bot_health.get(bid) == "发送异常":
                    self._bot_health[bid] = "未验证"
            active = {r["id"]: r for r in active_rooms(cfg)}
            for kind, schedule, setting in (("live", self._next_live, "poll_interval"),
                                            ("dynamic", self._next_dyn, "dynamic_poll_interval")):
                for rid in list(schedule):
                    if rid not in active or old["settings"][setting] != cfg["settings"][setting]:
                        schedule.pop(rid)
            for rid in set(self._dyn_clients) | set(self._dyn_backoff):
                before = room_by_id(old, rid) or {}
                after = active.get(rid, {})
                changed = (before.get("dynamic_uid") or before.get("uid")) != (after.get("dynamic_uid") or after.get("uid"))
                if changed or rid not in active:
                    self._dyn_backoff.pop(rid, None)
                if changed or rid not in active or any(
                    old["settings"]["dynamics"].get(k) != cfg["settings"]["dynamics"].get(k)
                    for k in ("bili_cookie", "feed_retries", "retry_delay")):
                    self._dyn_clients.pop(rid, None)
            self._health = {k:v for k,v in self._health.items() if k[0] in active}
            with self._state_lock:
                dirty = False
                for rid, st in self.store.state.get("rooms", {}).items():
                    queue = st.get("pending", [])
                    keep = [it for it in queue if self._allowed(active.get(rid), cfg, it)]
                    if len(keep) != len(queue):
                        st["pending"] = keep
                        dirty = True
                if dirty:
                    self._save_state()
        self._wake.set()

    def _fetch_live(self, rid):
        now = time.monotonic()
        until, name = self._profiles.get(rid, (0, ""))
        info = bilibili.fetch_room_info(rid, profile=False)
        if now >= until and not any(str(r.get("room_id")) == str(rid) and r.get("up_name")
                                     for r in self.config["rooms"]):
            try:
                name = bilibili.fetch_up_info(info["uid"], timeout=4)["uname"]
            except Exception:
                pass
            self._profiles[rid] = (now + (21600 if name else 300), name)
        info["up_name"] = name
        return info

    def _mark(self, room, kind, status):
        with self._lock:
            self._health[room["id"], kind] = (status, time.time())

    def health(self):
        with self._lock:
            return self._health.copy(), self._bot_health.copy()

    def _record(self, room, kind, group, result):
        with self._state_lock:
            rows = self.store.state.setdefault("history", [])
            rows.append([time.strftime("%m-%d %H:%M:%S"), str(room.get("up_name") or room["room_id"]),
                         kind, group.get("name") or "未命名群", result])
            del rows[:-200]
        with self._lock:
            bid = room["bot_id"]
            failures = self._bot_failures.setdefault(bid, set())
            if result == "成功":
                failures.discard(group.get("openid"))
            else:
                failures.add(group.get("openid"))
            self._bot_health[bid] = "发送异常" if failures else "发送成功"

    @staticmethod
    def _allowed(room, cfg, item):
        if not room or not isinstance(item, dict) or room.get("bot_id") != item.get("bot_id"):
            return False
        kind = item.get("kind") or str(item.get("key", "")).split(":")[0]
        flag = {"open":"enable_live", "close":"enable_live", "video":"enable_videos",
                "dynamic":"enable_dynamics"}.get(kind)
        return bool(flag and (close_enabled(cfg, room) if kind == "close" else room.get(flag, True)) and any(
            g.get("id") == item.get("group_id") and g.get("openid") == item.get("openid")
            for g in target_groups(cfg, room)))

    def _summary(self, key, message, *args):
        now = time.monotonic()
        if now >= self._last_summary.get(key, 0):
            self._last_summary[key] = now + 600
            self.log.info(message, *args)
        else:
            self.log.debug(message, *args)

    def _client_for(self, bot_id):
        with self._lock:
            c = self._clients.get(bot_id)
        if c:
            return c
        bot = bot_by_id(self.config, bot_id)
        if self._bot_health.get(bot_id) == "密钥不可用":
            return None
        c = self._make_client(bot, self.config)
        if c:
            with self._lock:
                self._clients[bot_id] = c
        return c

    # ------------------------------------------------------------ 调度
    def reconnect(self):
        """重新建立网络会话，保留去重基线和风控退避。"""
        with self._lock:
            transport.reset(self.config["settings"].get("proxy_mode"))
            self._dyn_clients.clear()
            self._build_clients()
            self.offline = False
            clients = list(self._clients.items())
        self.request_poll()
        if clients and self.is_running():
            threading.Thread(target=self._refresh_tokens, args=(clients,), daemon=True,
                             name="reconnect-verify").start()

    def _refresh_tokens(self, clients):
        for bid, client in clients:
            if self._stop.is_set() or self._clients.get(bid) is not client:
                continue
            try:
                client.token()
                status = "已验证"
            except Exception:
                status = "验证失败"
            with self._lock:
                if self._clients.get(bid) is client and self._bot_health.get(bid) == "未验证":
                    self._bot_health[bid] = status

    def request_poll(self, room_id=None, kind=None):
        """kind: None / 'live' / 'dynamic'；room_id=None 表示所有房间。立即唤醒调度。"""
        with self._lock:
            for r in self.config.get("rooms", []):
                if room_id is not None and r.get("id") != room_id:
                    continue
                if kind in (None, "live") and (r.get("enable_live", True) or close_enabled(self.config, r)):
                    self._next_live[r["id"]] = 0
                if kind in (None, "dynamic") and (r.get("enable_dynamics", True)
                                                  or r.get("enable_videos", True)):
                    self._next_dyn[r["id"]] = 0
        self._wake.set()

    def _scheduler_loop(self, stop, gen):
        started = time.monotonic()
        while not stop.is_set():
            self._wake.clear()
            deadline = None
            try:
                with self._lock:
                    cfg = self.config
                    settings = cfg.get("settings") or {}
                    live_iv = max(5, int(settings.get("poll_interval", 10)))
                    dyn_iv = max(30, int(settings.get("dynamic_poll_interval", 60)))
                    active = [] if self.offline else active_rooms(cfg)
                    now = time.monotonic()
                    for idx, room in enumerate(active):
                        rid = room["id"]
                        if room.get("enable_live", True) or close_enabled(cfg, room):
                            due = self._next_live.get(rid)
                            if due is None:
                                due = started + min(2.0, 0.25 * idx)
                                self._next_live[rid] = due
                            if now >= due and ("live", rid) not in self._running:
                                self._next_live[rid] = now + live_iv
                                self._submit_locked("live", room, cfg, gen)
                            if ("live", rid) not in self._running:
                                deadline = min(deadline or float("inf"), self._next_live[rid])
                        if room.get("enable_dynamics", True) or room.get("enable_videos", True):
                            due = self._next_dyn.get(rid)
                            if due is None:
                                due = started + 0.8 + min(3.0, 0.4 * idx)
                                self._next_dyn[rid] = due
                            if now >= due and ("dynamic", rid) not in self._running:
                                self._next_dyn[rid] = now + dyn_iv
                                self._submit_locked("dynamic", room, cfg, gen)
                            if ("dynamic", rid) not in self._running:
                                deadline = min(deadline or float("inf"), self._next_dyn[rid])
            except Exception:
                self.log.exception("scheduler loop error")
                deadline = time.monotonic() + 1
            if not stop.is_set():
                self._wake.wait(None if deadline is None else max(0, deadline - time.monotonic()))

    def _submit_locked(self, kind, room, cfg, gen):
        key = (kind, room["id"])
        if key in self._running:
            return
        self._running.add(key)
        try:
            self._workers[kind].submit(self._job_wrapper, gen, key, kind, room, cfg)
        except Exception:
            self._running.discard(key)
            raise

    def _job_wrapper(self, gen, key, kind, room, cfg):
        def valid():
            if gen != self._gen or self._stop.is_set():
                return False
            current = self.config
            if cfg is current:
                return True
            return (close_enabled(cfg, room) == close_enabled(current, room) and
                    room == room_by_id(current, room["id"]) and
                    (kind != "dynamic" or cfg["settings"]["dynamics"].get("bili_cookie") == current["settings"]["dynamics"].get("bili_cookie")) and
                    bot_by_id(cfg, room["bot_id"]) == bot_by_id(current, room["bot_id"]) and
                    target_groups(cfg, room) == target_groups(current, room))
        self._image_cache.sizes = {}
        try:
            with scope(valid):
                if kind == "live":
                    self._poll_live(room, cfg)
                else:
                    self._poll_dynamic(room, cfg)
        except Superseded:
            with self._lock:
                for pair, owner in list(self._at_owners.items()):
                    if owner == threading.get_ident():
                        self._release_at_all(*pair, kind)
            self.log.debug("忽略已取消任务 %s", key)
        except Exception as e:
            self._mark(room, kind, "异常")
            self.log.error("%s 任务失败（房间 %s）：%s", kind, room.get("room_id"), e)
        finally:
            self._image_cache.sizes = {}
            with self._lock:
                self._running.discard(key)
            self._wake.set()

    # ------------------------------------------------------------ 通用
    @staticmethod
    def _text_from_template(template, fallback, **values):
        try:
            return strip_at_all(safe_format(template, values))
        except Exception:
            return strip_at_all(escape_markdown(fallback))

    def _save_state(self):
        # 调用方应处于 self._state_lock（store._lock，可重入）
        self.store.save_state()

    # ------------------------------------------------------------ @全体 / Markdown
    @staticmethod
    def _at_all_day():
        """官方每日额度按自然日（UTC+8）计算。"""
        return datetime.now(AT_ALL_TZ).strftime("%Y%m%d")

    def _claim_at_all(self, bot_id, openid, kind):
        """发送前在内存中预留某机器人某群当天的 @全体名额。

        只有消息发送成功（或结果不确定）才写入 state 的已用日期；发送前
        就失败会 release，不消耗额度。返回 False 表示今日不可再用。
        """
        if not bot_id or not openid or openid.startswith("c2c:"):
            return False
        today = self._at_all_day()
        key = (str(bot_id), str(openid))
        with self._lock:
            with self._state_lock:
                usage = self.store.state.setdefault("at_all_usage", {})
                if not isinstance(usage, dict):
                    usage = {}
                    self.store.state["at_all_usage"] = usage
                bot_usage = usage.setdefault(str(bot_id), {})
                if not isinstance(bot_usage, dict):
                    bot_usage = {}
                    usage[str(bot_id)] = bot_usage
                if str(bot_usage.get(openid) or "") == today:
                    self.log.info("@全体跳过（今日已用）：bot=%s group=%s kind=%s",
                                  bot_id, openid, kind)
                    return False
            if key in self._at_all_reserved:
                self.log.info("@全体跳过（今日已用）：bot=%s group=%s kind=%s",
                              bot_id, openid, kind)
                return False
            self._at_all_reserved.add(key)
            self._at_owners[key] = threading.get_ident()
        self.log.info("@全体额度已预留：bot=%s group=%s kind=%s day=%s",
                      bot_id, openid, kind, today)
        return True

    def _commit_at_all(self, bot_id, openid, kind):
        """发送成功/结果不确定：把当天的已用日期写入 state。"""
        key = (str(bot_id), str(openid))
        today = self._at_all_day()
        with self._lock:
            self._at_all_reserved.discard(key)
            self._at_owners.pop(key, None)
            with self._state_lock:
                usage = self.store.state.setdefault("at_all_usage", {})
                if not isinstance(usage, dict):
                    usage = {}
                    self.store.state["at_all_usage"] = usage
                bot_usage = usage.setdefault(str(bot_id), {})
                if not isinstance(bot_usage, dict):
                    bot_usage = {}
                    usage[str(bot_id)] = bot_usage
                bot_usage[openid] = today
                self._save_state()
        self.log.info("@全体额度已使用：bot=%s group=%s kind=%s day=%s",
                      bot_id, openid, kind, today)

    def _release_at_all(self, bot_id, openid, kind):
        """消息在真正发出前失败：释放内存预留，不写已用日期。"""
        with self._lock:
            self._at_all_reserved.discard((str(bot_id), str(openid)))
            self._at_owners.pop((str(bot_id), str(openid)), None)
        self.log.info("@全体额度已释放（消息未发出）：bot=%s group=%s kind=%s",
                      bot_id, openid, kind)

    @staticmethod
    def _at_all_error_keeps_quota(exc):
        """发送调用抛错后是否仍需记为已用。

        HTTP 4xx 明确拒绝（429/408/425 除外）视为未发出；网络错误、超时
        或 5xx 等结果不确定，宁可不重复 @所有人，也不冒超发风险。
        """
        if isinstance(exc, QQHTTPError):
            try:
                status = int(getattr(exc, "status", 0) or 0)
            except (TypeError, ValueError):
                return True
            if 400 <= status < 500:
                return status in (408, 425, 429)
        return True

    @staticmethod
    def _image_size(data):
        if not data:
            return None
        try:
            from PIL import Image
            with Image.open(io.BytesIO(data)) as im:
                w, h = im.size
                if w > 0 and h > 0:
                    return int(w), int(h)
        except Exception:
            return None
        return None

    @staticmethod
    def _markdown_image(alt, url, size=None):
        if size:
            return "![%s #%dpx #%dpx](%s)" % (alt, int(size[0]), int(size[1]), url)
        return "![%s](%s)" % (alt, url)

    def _fetch_image_bytes(self, url, limit=10 * 1024 * 1024):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": bilibili.BILI_UA,
                "Referer": "https://www.bilibili.com/",
            })
            with transport.open_other(req, timeout=15) as r:
                data = r.read(limit + 1)
            if len(data) > limit:
                return None
            return data
        except Exception as e:
            self.log.debug("读取图片尺寸失败：%s", e)
            return None

    @staticmethod
    def _send_caption(client, openid, text):
        text = normal_size(text)
        if has_bold(text):
            try:
                return client.send_markdown(openid, text)
            except TransientError:
                raise
            except QQHTTPError as exc:
                if exc.status not in (400, 403) or text.startswith(AT_ALL_TAG):
                    raise
        return client.send_text(openid, plain_caption(text))

    def _send_markdown_notice(self, client, openid, text, image_url="", image_data=None,
                              filename="notice.png", alt="海月Fairy", at_all=False,
                              on_send_attempt=None):
        """发送一条 Markdown：图片在上 →（可选 @全体）→ 文案。

        注意：QQ 的 msg_type=7 只读取 media 字段，content 里的文字不会显示。
        所以图文必须用 msg_type=2 的 Markdown。

        本地图片先走素材管理换成 qqbot-media:// 引用，发送后删除素材释放额度；
        公网图片直接引用；无图则发普通文本消息。本方法只尝试一次。
        """
        text = normal_size(strip_at_all(text))
        uploaded_id = None
        try:
            url = image_url or ""
            size = None
            if image_data:
                res = client.upload_media_image(image_data, filename)
                url = (res or {}).get("url") or ""
                uploaded_id = (res or {}).get("image_id")
                size = self._image_size(image_data)
            elif url:
                sizes = getattr(self._image_cache, "sizes", {})
                if url not in sizes:
                    blob = self._fetch_image_bytes(url)
                    sizes[url] = self._image_size(blob) if blob else None
                size = sizes[url]
            if url:
                content = self._markdown_image(alt, url, size)
                if at_all:
                    content += "\n" + AT_ALL_TAG
                content += "\n" + text
                if on_send_attempt:
                    on_send_attempt()
                client.send_markdown(openid, content)
            elif at_all:
                if on_send_attempt:
                    on_send_attempt()
                self._send_caption(client, openid, AT_ALL_TAG + "\n" + text)
            else:
                if on_send_attempt:
                    on_send_attempt()
                self._send_caption(client, openid, text)
            return True
        finally:
            if uploaded_id:
                try:
                    client.delete_media_image(uploaded_id)
                except Exception as e:
                    self.log.debug("删除图文素材失败（不影响已发送消息）：%s", e)

    # ------------------------------------------------------------ pending（仅开播/下播）
    def _queue_pending(self, room_id, bot_id, event_key, text, cover_url, target, kind=None, session=""):
        now = time.time()
        item = {
            "_pid": uuid.uuid4().hex,
            "bot_id": bot_id,
            "key": event_key,
            "kind": kind or event_key,
            "session": session,
            "openid": target.get("openid"),
            "name": target.get("name") or target.get("openid"),
            "group_id": target.get("id"),
            "text": text,
            "cover": cover_url or "",
            "created": now,
            "expires": now + PENDING_MAX_AGE,
            "attempts": 0,
        }
        with self._state_lock:
            checkpoint()
            st = room_state(self.store.state, room_id)
            pending = st.get("pending")
            if not isinstance(pending, list):
                pending = []
            for i, old in enumerate(pending):
                if (isinstance(old, dict) and old.get("key") == event_key
                        and old.get("openid") == item["openid"]):
                    pending[i] = item
                    break
            else:
                pending.append(item)
            st["pending"] = pending
            # 调用者与发送进度一起原子保存，避免同一事件重复写盘。
        self.log.warning("已把失败群加入延迟补发队列：key=%s group=%s（%ss内重试）",
                         event_key, item["name"], PENDING_MAX_AGE)

    def _drop_pending_key(self, st, key):
        pending = st.get("pending")
        if not isinstance(pending, list) or not pending:
            return
        keep = [it for it in pending
                if not (isinstance(it, dict) and it.get("key") == key)]
        if len(keep) != len(pending):
            st["pending"] = keep
            self._save_state()
            self.log.info("已清理过期的 %s 补发队列 %s 条", key, len(pending) - len(keep))

    def _send_pending_item(self, client, item, settings):
        openid = item["openid"]
        text = item.get("text") or ""
        cover = item.get("cover") or ""
        combine = bool(settings.get("combine_media_text", True))
        if combine and settings.get("send_cover", True) and cover:
            try:
                retry_qq("补发合并封面+文案至 %s" % openid,
                         lambda: self._send_markdown_notice(
                             client, openid, text, image_url=cover,
                             alt="海月Fairy"),
                         attempts=2, logger=self.log)
                return
            except Exception as e:
                self.log.warning("补发合并消息失败（%s），尝试纯文字：%s", openid, e)
        retry_qq("补发文字至 %s" % openid, lambda: self._send_caption(client, openid, text),
                 attempts=2, logger=self.log)

    def cancel_pending(self, rid, pid):
        with self._state_lock:
            if not pid or any(k[0] == rid for k in self._flushing):
                return False
            st = self.store.state["rooms"].get(rid, {})
            queue = st.get("pending", [])
            keep = [it for it in queue if it.get("_pid") != pid]
            if len(keep) == len(queue):
                return False
            st["pending"] = keep
            self._save_state()
            return True

    def _flush_pending(self, room, cfg, *, dynamic_only=False, live=None, session=""):
        rid = room["id"]
        bot_id = room.get("bot_id")
        # 不同房间、不同类型互不阻塞，按记录 ID 合并结果。
        flight = (rid, dynamic_only)
        with self._state_lock:
            if flight in self._flushing:
                return 0
            self._flushing.add(flight)
        try:
            with self._state_lock:
                st = room_state(self.store.state, rid)
                raw = st.get("pending")
                if not isinstance(raw, list):
                    raw = []
                dirty = False
                for it in raw:
                    if isinstance(it, dict) and not it.get("_pid"):
                        it["_pid"] = uuid.uuid4().hex
                        dirty = True
                pending = copy.deepcopy(raw)
            if not pending:
                return 0
            client = self._client_for(bot_id)
            if not client:
                return 0
            settings = cfg["settings"]
            now = time.time()
            handled = set()       # 已成功/已过期/无效：补发结束后删除
            attempts = {}         # 仍保留的失败项：更新尝试次数
            sent = 0
            for item in pending:
                pid = item.get("_pid") if isinstance(item, dict) else None
                if not isinstance(item, dict) or not item.get("openid"):
                    if pid:
                        handled.add(pid)
                    continue
                checkpoint()
                key = item.get("key")
                if not self._allowed(room, cfg, item):
                    handled.add(pid)
                    continue
                if key not in ("open", "close") and not dynamic_only:
                    continue
                if key in ("open", "close"):
                    if dynamic_only:
                        continue
                    if live is not None and ((key == "open") != bool(live) or
                            (live and session and item.get("session") and item["session"] != session)):
                        handled.add(pid)
                        continue
                if item.get("bot_id") and item.get("bot_id") != bot_id:
                    self.log.warning("丢弃属于其它机器人的补发项：%s", item.get("name"))
                    handled.add(pid)
                    continue
                name = item.get("name") or item.get("openid")
                if now < float(item.get("created") or 0) - 120 or now >= float(item.get("expires") or 0):
                    self.log.warning("补发已过期：key=%s group=%s", item.get("key"), name)
                    handled.add(pid)
                    continue
                if int(item.get("attempts") or 0) >= PENDING_MAX_ATTEMPTS:
                    self.log.warning("补发达到上限 %s 次：group=%s", PENDING_MAX_ATTEMPTS, name)
                    handled.add(pid)
                    continue
                try:
                    self._send_pending_item(client, item, settings)
                    sent += 1
                    self._record(room, "补发", item, "成功")
                    # 立即确认已成功的单项，停止/重载不会让它重新进入下轮。
                    with self._state_lock:
                        st = self.store.state["rooms"].get(rid)
                        if st:
                            st["pending"] = [i for i in st["pending"] if i.get("_pid") != pid]
                            self._save_state()
                    self.log.info("补发成功：key=%s group=%s", item.get("key"), name)
                except Exception as e:
                    self._record(room, "补发", item, "失败")
                    attempts[pid] = int(item.get("attempts") or 0) + 1
                    self.log.warning("补发失败：key=%s group=%s attempts=%s/%s：%s",
                                     item.get("key"), name, attempts[pid],
                                     PENDING_MAX_ATTEMPTS, e)
            if handled or attempts or dirty:
                with self._state_lock:
                    st = room_state(self.store.state, rid)
                    current = st.get("pending")
                    if not isinstance(current, list):
                        current = []
                    new = []
                    for it in current:
                        if isinstance(it, dict) and it.get("_pid") in handled:
                            continue
                        if isinstance(it, dict) and it.get("_pid") in attempts:
                            it["attempts"] = attempts[it.get("_pid")]
                        new.append(it)
                    st["pending"] = new
                    self._save_state()
            return sent
        finally:
            with self._state_lock:
                self._flushing.discard(flight)

    # ------------------------------------------------------------ 开播/下播发送
    def _send_live_group(self, client, target, text, cover_url, settings, allow_at_all=False):
        openid = target.get("openid")
        bot_id = getattr(client, "bot_id", "")
        text = strip_at_all(text)
        combine = bool(settings.get("combine_media_text", True))
        use_cover = bool(settings.get("send_cover", True)) and bool(cover_url)
        err = None
        if allow_at_all and self._claim_at_all(bot_id, openid, "open"):
            at_attempted = False

            def _mark_attempt():
                nonlocal at_attempted
                at_attempted = True

            try:
                if combine and use_cover:
                    self._send_markdown_notice(client, openid, text,
                                               image_url=cover_url,
                                               alt="海月Fairy", at_all=True,
                                               on_send_attempt=_mark_attempt)
                else:
                    _mark_attempt()
                    self._send_caption(client, openid, AT_ALL_TAG + "\n" + text)
                self._commit_at_all(bot_id, openid, "open")
                self.log.info("已发送带@全体开播提醒 -> %s", openid)
                if (not combine) and use_cover:
                    try:
                        retry_qq("旧版两步封面至 %s" % openid,
                                 lambda: client.send_cover(openid, cover_url),
                                 attempts=2, logger=self.log)
                    except Exception as e:
                        self.log.warning("旧版封面发送失败（%s）：%s", openid, e)
                return True, None
            except Exception as e:
                if at_attempted and self._at_all_error_keeps_quota(e):
                    self._commit_at_all(bot_id, openid, "open")
                else:
                    self._release_at_all(bot_id, openid, "open")
                self.log.warning("@全体开播提醒到 %s 发送失败，降级为不带@的普通消息：%s",
                                 openid, e)
        try:
            if combine and use_cover:
                try:
                    retry_qq("合并封面+文案至 %s" % openid,
                             lambda: self._send_markdown_notice(
                                 client, openid, text, image_url=cover_url,
                                 alt="海月Fairy"),
                             logger=self.log)
                    self.log.info("已发送合并封面+文案 -> %s", openid)
                    return True, None
                except Exception as e:
                    err = e
                    self.log.error("发送到 %s 重试后失败：%s", openid, e)
                    try:
                        retry_qq("降级纯文字至 %s" % openid,
                                 lambda: self._send_caption(client, openid, text),
                                 attempts=2, logger=self.log)
                        self.log.info("已降级发送纯文字 -> %s", openid)
                        return True, None
                    except Exception as e2:
                        return False, e2
            else:
                try:
                    retry_qq("文字至 %s" % openid, lambda: self._send_caption(client, openid, text),
                             logger=self.log)
                    self.log.info("已发送文字 -> %s", openid)
                    if (not combine) and use_cover:
                        try:
                            retry_qq("封面至 %s" % openid,
                                     lambda: client.send_cover(openid, cover_url),
                                     attempts=2, logger=self.log)
                            self.log.info("已发送旧版两步封面 -> %s", openid)
                        except Exception as e:
                            self.log.warning("旧版封面发送失败（%s）：%s", openid, e)
                    return True, None
                except Exception as e:
                    return False, e
        except Exception as e:
            return False, e

    def _deliver_live(self, room, cfg, text, cover, event_key, st, session=""):
        """向房间的群发送一条开播/下播通知；返回成功数。"""
        bot_id = room.get("bot_id")
        targets = target_groups(cfg, room)
        settings = cfg["settings"]
        if not targets:
            self.log.warning("直播间 %s 没有可用接收对象，跳过 %s 通知并推进状态",
                             room.get("room_id"), event_key)
            return 0
        client = self._client_for(bot_id)
        if not client:
            self.log.error("直播间 %s 的负责机器人不可用，无法发送", room.get("room_id"))
            return 0
        ok = 0
        failed = []
        allow_at_all = (event_key == "open" and effective_at_all(settings, room, "open"))
        for target in targets:
            checkpoint()
            sent_ok, err = self._send_live_group(client, target, text, cover, settings,
                                                 allow_at_all=allow_at_all)
            self._record(room, "开播" if event_key == "open" else "下播", target, "成功" if sent_ok else "失败")
            if sent_ok:
                ok += 1
            else:
                failed.append((target, err))
                self.log.error("发送到 %s 最终失败：%s", target.get("name") or target.get("openid"), err)
        if ok > 0 and failed:
            for target, err in failed:
                if isinstance(err, TransientError):
                    self._queue_pending(room["id"], bot_id, event_key, text, cover or "", target, session=session)
        return ok

    # ------------------------------------------------------------ 直播轮询
    def _poll_live(self, room, cfg):
        rid = room["id"]
        settings = cfg["settings"]
        log = self.log
        try:
            info = self._room_fetcher(int(room["room_id"]))
        except Exception as e:
            checkpoint()
            self._mark(room, "live", "失败")
            log.warning("直播间 %s 查询失败：%s", room.get("room_id"), e)
            return
        checkpoint()
        self._mark(room, "live", "正常")
        live = 1 if int(info.get("live_status") or 0) == 1 else 0
        title = info.get("title") or ""
        cover = info.get("user_cover") or ""
        with self._state_lock:
            st = room_state(self.store.state, rid)
            prev = st.get("live_status")
        self._image_cache.sizes = {}
        self._flush_pending(room, cfg, live=live, session=info.get("live_time") or "")
        self._summary((rid, "live"), "直播间 %s 轮询：live_status=%s prev=%s title=%r",
                 room.get("room_id"), live, prev, title)
        enabled = room.get("enable_live", True) if live else close_enabled(cfg, room)
        if prev != live and not enabled:
            with self._state_lock:
                st = room_state(self.store.state, rid)
                st.update(live_status=live, last_title=title,
                          started_at=(info.get("live_time") or time.strftime("%Y-%m-%d %H:%M:%S")) if live else "")
                self._drop_pending_key(st, "close" if live else "open")
                self._save_state()
            return
        if prev is None:
            with self._state_lock:
                st = room_state(self.store.state, rid)
                st["live_status"] = live
                st["last_title"] = title
                if live == 1:
                    st["started_at"] = info.get("live_time") or ""
                self._save_state()
            log.info("直播间 %s 初始状态已保存（live=%s）", room.get("room_id"), live)
            return
        name = room.get("up_name") or info.get("up_name") or "UP"
        if prev == 0 and live == 1:
            text = self._text_from_template(
                settings["templates"]["open"],
                "【开播提醒】%s 开播啦~\n%s\nhttps://live.bilibili.com/%s" % (
                    name, title, room.get("room_id")),
                name=name, title=title, room_id=room.get("room_id"))
            targets = target_groups(cfg, room)
            sent = self._deliver_live(room, cfg, text, cover, "open", st, session=info.get("live_time") or "")
            if targets and sent == 0:
                with self._state_lock:
                    self._save_state()
                log.error("直播间 %s 开播通知全部发送失败，下一轮重试", room.get("room_id"))
                return
            with self._state_lock:
                st = room_state(self.store.state, rid)
                self._drop_pending_key(st, "close")
                st["live_status"] = 1
                st["started_at"] = info.get("live_time") or time.strftime("%Y-%m-%d %H:%M:%S")
                st["last_title"] = title
                st["last_notify_ts"] = time.time()
                st["last_notify_kind"] = "open"
                self._save_state()
            log.info("开播通知已处理：房间 %s，成功数 %s", room.get("room_id"), sent)
        elif prev == 1 and live == 0:
            duration = fmt_duration(st.get("started_at", ""))
            text = self._text_from_template(
                settings["templates"]["close"],
                "【下播提醒】%s 下播啦！\n直播时长：%s" % (name, duration),
                name=name, duration=duration)
            targets = target_groups(cfg, room)
            sent = self._deliver_live(room, cfg, text, None, "close", st)
            if targets and sent == 0:
                with self._state_lock:
                    self._save_state()
                log.error("直播间 %s 下播通知全部发送失败，下一轮重试", room.get("room_id"))
                return
            with self._state_lock:
                st = room_state(self.store.state, rid)
                self._drop_pending_key(st, "open")
                st["live_status"] = 0
                st["started_at"] = ""
                st["last_notify_ts"] = time.time()
                st["last_notify_kind"] = "close"
                self._save_state()
            log.info("下播通知已处理：房间 %s，时长 %s，成功数 %s",
                     room.get("room_id"), duration, sent)
        else:
            if title != st.get("last_title"):
                with self._state_lock:
                    st = room_state(self.store.state, rid)
                    st["last_title"] = title
                    self._save_state()

    # ------------------------------------------------------------ 动态
    def _make_dynamic_client(self, room, settings):
        dyn = settings.get("dynamics") or {}
        uid = int(room.get("dynamic_uid") or room.get("uid") or 0)
        return BiliDynamicClient(uid, cookie=dyn.get("bili_cookie") or "",
                                 retries=int(dyn.get("feed_retries", 4)),
                                 retry_delay=float(dyn.get("retry_delay", 2)),
                                 logger=self.log)

    def _get_dynamic_client(self, room, settings):
        rid = room["id"]
        with self._lock:
            c = self._dyn_clients.get(rid)
        if c is None:
            c = self._dynamic_factory(room, settings) if self._dynamic_factory else \
                self._make_dynamic_client(room, settings)
            with self._lock:
                checkpoint()
                self._dyn_clients[rid] = c
        return c

    def _dynamic_message_text(self, d, settings, kind="dynamic"):
        templates = settings.get("templates") or {}
        if kind == "video":
            return video_text(d, templates.get("video") or templates.get("dynamic") or "")
        return dynamic_text(d, templates.get("dynamic") or "")

    def _send_dynamic_legacy(self, d, settings, client, targets, kind="dynamic", room=None):
        text = strip_at_all(self._dynamic_message_text(d, settings, kind))
        allow_at = bool(room) and effective_at_all(settings, room, kind)
        ok = 0
        ok_targets = []
        failed = []
        bot_id = getattr(client, "bot_id", "")
        for g in targets:
            checkpoint()
            openid = g.get("openid")
            if not openid:
                continue
            if allow_at and self._claim_at_all(bot_id, openid, kind):
                at_attempted = False
                try:
                    at_attempted = True
                    self._send_caption(client, openid, AT_ALL_TAG + "\n" + text)
                    self._commit_at_all(bot_id, openid, kind)
                    self.log.info("旧版带@全体%s文字已发送 -> %s（%s）",
                                  "新视频" if kind == "video" else "动态", openid, d.get("id"))
                    ok += 1
                    ok_targets.append(g)
                    continue
                except Exception as e:
                    if at_attempted and self._at_all_error_keeps_quota(e):
                        self._commit_at_all(bot_id, openid, kind)
                    else:
                        self._release_at_all(bot_id, openid, kind)
                    self.log.warning("@全体提醒到 %s 发送失败，降级为普通文字：%s", openid, e)
            try:
                retry_qq("动态文字至 %s" % openid, lambda: self._send_caption(client, openid, text),
                         attempts=2, logger=self.log)
                self.log.info("旧版动态文字已发送 -> %s（%s）", openid, d.get("id"))
                ok += 1
                ok_targets.append(g)
            except Exception as e:
                failed.append((g, e))
                self.log.error("旧版动态文字到 %s 失败：%s", openid, e)
        if ok == 0:
            return 0, failed
        tmp = None
        try:
            png, tmp = shot_mod.render_dynamic_card(
                d, self._browser_resolver(settings),
                max_images=int(settings["dynamics"].get("max_images", 4)), logger=self.log)
            data = open(png, "rb").read()
            for g in ok_targets:
                try:
                    retry_qq("旧版动态卡片至 %s" % g["openid"],
                             lambda: client.send_image_data(
                                 g["openid"], data, "dynamic_%s.png" % d.get("id")),
                             attempts=2, logger=self.log)
                except Exception as e:
                    self.log.warning("旧版动态卡片到 %s 失败：%s", g.get("openid"), e)
        except Exception as e:
            self.log.warning("动态截图失败，降级使用原图：%s", e)
            imgs = d.get("images") or []
            if imgs:
                for g in ok_targets:
                    try:
                        retry_qq("动态原图至 %s" % g.get("openid"),
                                 lambda: client.send_cover(g["openid"], imgs[0]),
                                 attempts=2, logger=self.log)
                    except Exception as e2:
                        self.log.warning("动态原图到 %s 失败：%s", g.get("openid"), e2)
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        return ok, failed

    def _send_dynamic(self, d, settings, client, targets, kind="dynamic", room=None):
        """默认：每个群一条「图片在上 + 文案在下」的 Markdown 消息。

        QQ 的 msg_type=7 只显示 media，不显示 content，故图文合一需要
        msg_type=2。若该类通知启用 @全体 且本群今日额度可用，则在图片与
        文案之间插入 @全体；失败立即降级为不带 @ 的普通图文。
        """
        if not settings.get("combine_media_text", True):
            return self._send_dynamic_legacy(d, settings, client, targets, kind=kind, room=room)
        text = strip_at_all(self._dynamic_message_text(d, settings, kind))
        allow_at = bool(room) and effective_at_all(settings, room, kind)
        bot_id = getattr(client, "bot_id", "")
        tmp = None
        png = None
        failed = []
        if settings["dynamics"].get("screenshot", True):
            try:
                b = self._browser_resolver(settings)
                if not b:
                    raise browser_mod.BrowserError("未检测到可用浏览器")
                png, tmp = shot_mod.render_dynamic_card(
                    d, b, max_images=int(settings["dynamics"].get("max_images", 4)),
                    logger=self.log)
            except Exception as e:
                self.log.warning("动态卡片截图失败，将降级：%s", e)
        data = None
        if png:
            try:
                with open(png, "rb") as f:
                    data = f.read()
            except Exception as e:
                self.log.warning("读取动态卡片失败：%s", e)
        ok = 0
        try:
            for g in targets:
                checkpoint()
                openid = g.get("openid")
                if not openid:
                    continue
                if allow_at and self._claim_at_all(bot_id, openid, kind):
                    at_attempted = False

                    def _mark_attempt():
                        nonlocal at_attempted
                        at_attempted = True

                    try:
                        img_url = ""
                        if not data and d.get("images"):
                            img_url = d["images"][0]
                        self._send_markdown_notice(
                            client, openid, text, image_url=img_url, image_data=data,
                            filename="dynamic_%s.png" % d.get("id"), alt="B站动态",
                            at_all=True, on_send_attempt=_mark_attempt)
                        self._commit_at_all(bot_id, openid, kind)
                        self.log.info("已发送带@全体%s提醒 -> %s（%s）",
                                      "新视频" if kind == "video" else "动态",
                                      openid, d.get("id"))
                        ok += 1
                        continue
                    except Exception as e:
                        if at_attempted and self._at_all_error_keeps_quota(e):
                            self._commit_at_all(bot_id, openid, kind)
                        else:
                            self._release_at_all(bot_id, openid, kind)
                        self.log.warning("@全体提醒到 %s 发送失败，降级为普通图文：%s", openid, e)
                try:
                    if data:
                        retry_qq("动态卡片+文案至 %s" % openid,
                                 lambda: self._send_markdown_notice(
                                     client, openid, text, image_data=data,
                                     filename="dynamic_%s.png" % d.get("id"),
                                     alt="B站动态"),
                                 attempts=2, logger=self.log)
                        self.log.info("已发送合并动态卡片+文案 -> %s（%s）", openid, d.get("id"))
                    elif d.get("images"):
                        retry_qq("动态原图+文案至 %s" % openid,
                                 lambda: self._send_markdown_notice(
                                     client, openid, text,
                                     image_url=d["images"][0], alt="B站动态"),
                                 attempts=2, logger=self.log)
                        self.log.info("已发送合并动态原图+文案 -> %s（%s）", openid, d.get("id"))
                    else:
                        retry_qq("动态纯文字至 %s" % openid,
                                 lambda: self._send_caption(client, openid, text),
                                 attempts=2, logger=self.log)
                        self.log.info("已发送动态纯文字 -> %s（%s）", openid, d.get("id"))
                    ok += 1
                except Exception as e:
                    self.log.warning("动态合并发送到 %s 失败：%s", openid, e)
                    try:
                        retry_qq("动态降级文字至 %s" % openid,
                                 lambda: self._send_caption(client, openid, text),
                                 attempts=2, logger=self.log)
                        self.log.info("动态降级纯文字已发送 -> %s", openid)
                        ok += 1
                    except Exception as e2:
                        self.log.error("动态降级文字到 %s 也失败：%s", openid, e2)
                        failed.append((g, e2))
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        return ok, failed

    def _poll_dynamic(self, room, cfg):
        rid = room["id"]
        settings = cfg["settings"]
        dyn = settings["dynamics"]
        log = self.log
        if not (room.get("enable_dynamics", True) or room.get("enable_videos", True)):
            return
        # 动态的部分失败补发不依赖本轮是否出现新动态。
        self._image_cache.sizes = {}
        self._flush_pending(room, cfg, dynamic_only=True)
        uid = int(room.get("dynamic_uid") or room.get("uid") or 0)
        if uid <= 0:
            log.warning("直播间 %s 动态 UID 无效，跳过", room.get("room_id"))
            return
        with self._lock:
            backoff = self._dyn_backoff.get(rid, 0)
        if time.time() < backoff:
            return
        try:
            dc = self._get_dynamic_client(room, settings)
            items = dc.fetch_feed()
            checkpoint()
            self._mark(room, "dynamic", "登录失效" if getattr(dc, "login_expired", False) else "正常")
        except BiliRisk as e:
            checkpoint()
            with self._lock:
                self._dyn_backoff[rid] = time.time() + int(dyn.get("backoff_on_412", 600))
            self._mark(room, "dynamic", "风控退避")
            log.warning("B 站风控 412，直播间 %s 动态轮询暂停 %ss：%s",
                        room.get("room_id"), dyn.get("backoff_on_412", 600), e)
            return
        except Exception as e:
            self._mark(room, "dynamic", "失败")
            log.warning("直播间 %s 动态查询失败：%s", room.get("room_id"), e)
            return
        if not items:
            return
        parsed = [parse_dynamic(i, default_name=room.get("up_name") or "UP") for i in items]
        parsed = [p for p in parsed if p.get("id") and p.get("pub_ts", 0) > 0]
        if not parsed:
            return
        parsed.sort(key=lambda p: (p["pub_ts"], id_key(p)))
        self._summary((rid, "dynamic"), "直播间 %s 动态轮询：items=%s latest=%s", room.get("room_id"),
                 len(parsed), parsed[-1]["id"])
        with self._state_lock:
            st = room_state(self.store.state, rid)
            ds = st.setdefault("dynamics", {"last_pub_ts": 0, "last_id": "", "initialized": False})
            if not ds.get("initialized"):
                latest = parsed[-1]
                ds["last_pub_ts"] = latest["pub_ts"]
                ds["last_id"] = latest["id"]
                ds["initialized"] = True
                self._save_state()
                log.info("直播间 %s 动态基线已建立：id=%s pub_ts=%s",
                         room.get("room_id"), latest["id"], latest["pub_ts"])
                return
            last_ts = int(ds.get("last_pub_ts") or 0)
            last_id = str(ds.get("last_id") or "")
        targets = target_groups(cfg, room)
        if not targets:
            if (last_ts, last_id) == (parsed[-1]["pub_ts"], str(parsed[-1]["id"])):
                return
            with self._state_lock:
                ds2 = room_state(self.store.state, rid).setdefault("dynamics", {})
                ds2["last_pub_ts"] = parsed[-1]["pub_ts"]
                ds2["last_id"] = parsed[-1]["id"]
                ds2["initialized"] = True
                self._save_state()
            log.warning("直播间 %s 没有可用群，跳过动态通知并更新基线", room.get("room_id"))
            return

        def is_new(p):
            if p["pub_ts"] > last_ts:
                return True
            if p["pub_ts"] < last_ts:
                return False
            try:
                return int(p["id"]) > int(last_id or 0)
            except Exception:
                return p["id"] != last_id

        new_items = [p for p in parsed if is_new(p)]
        if not new_items:
            return
        log.info("直播间 %s 发现新动态：%s", room.get("room_id"), [p["id"] for p in new_items])
        client = self._client_for(room.get("bot_id"))
        if not client:
            log.error("直播间 %s 的机器人不可用，无法发送动态", room.get("room_id"))
            return
        sent_count = 0
        for index, p in enumerate(new_items):
            checkpoint()
            is_video = is_video_dynamic(p)
            if ((dyn.get("skip_live_rcmd", True) and is_live_rcmd(p)) or
                    not room.get("enable_videos" if is_video else "enable_dynamics", True)):
                # 仅合并无需投递的连续记录。已发送的消息仍然逐条落盘。
                with self._state_lock:
                    ds2 = room_state(self.store.state, rid).setdefault("dynamics", {})
                    ds2.update(last_pub_ts=p["pub_ts"], last_id=p["id"])
                    if index == len(new_items) - 1:
                        self._save_state()
                log.info("已按规则跳过动态：id=%s", p["id"])
                continue
            if sent_count >= int(dyn.get("max_per_cycle", 5)):
                with self._state_lock:
                    self._save_state()
                break
            kind = "video" if is_video else "dynamic"
            sent, failed = self._send_dynamic(p, settings, client, targets, kind=kind, room=room)
            bad = {g["id"] for g, _ in failed}
            for g in targets:
                self._record(room, "视频" if is_video else "动态", g,
                             "失败" if not sent or g["id"] in bad else "成功")
            if sent == 0:
                with self._state_lock:
                    self._save_state()
                log.error("动态 %s 所有群均发送失败，本轮停止，等待下次重试", p["id"])
                return
            if failed:
                for g, e in failed:
                    if isinstance(e, TransientError):
                        self._queue_pending(
                            rid, room.get("bot_id"), "dynamic:" + p["id"],
                            self._dynamic_message_text(p, settings, kind),
                            (p.get("images") or [""])[0], g, kind=kind)
                    else:
                        log.error("动态 %s 到 %s 发送失败（非瞬时，不补发）：%s",
                                  p["id"], g.get("name") or g.get("openid"), e)
            with self._state_lock:
                ds2 = room_state(self.store.state, rid).setdefault("dynamics", {})
                ds2["last_pub_ts"] = p["pub_ts"]
                ds2["last_id"] = p["id"]
                self._save_state()
            sent_count += 1
            log.info("%s已通知：id=%s type=%s action=%s",
                     "新视频" if is_video else "动态", p["id"], p["type"], p["action"])

    # ------------------------------------------------------------ 工具功能（UI 后台调用）
    def rebuild_baseline(self, room_id, attempts=3, wait_seconds=5):
        """重建某房间的动态基线（不发历史）。返回最新动态 dict；失败抛异常。"""
        cfg = copy.deepcopy(self.store.config)
        room = room_by_id(cfg, room_id)
        if not room:
            raise ValueError("直播间不存在")
        settings = cfg["settings"]
        dyn = settings["dynamics"]
        uid = int(room.get("dynamic_uid") or room.get("uid") or 0)
        dc = BiliDynamicClient(uid, cookie=dyn.get("bili_cookie") or "",
                               retries=int(dyn.get("feed_retries", 4)),
                               retry_delay=float(dyn.get("retry_delay", 2)), logger=self.log)
        last_err = None
        for i in range(max(1, attempts)):
            try:
                items = dc.fetch_feed()
                parsed = [parse_dynamic(x, default_name=room.get("up_name") or "UP") for x in items]
                parsed = [p for p in parsed if p.get("id") and p.get("pub_ts", 0) > 0]
                if parsed:
                    latest = max(parsed, key=lambda p: (p["pub_ts"], id_key(p)))
                    with self._state_lock:
                        ds = room_state(self.store.state, room_id).setdefault("dynamics", {})
                        ds["last_pub_ts"] = latest["pub_ts"]
                        ds["last_id"] = latest["id"]
                        ds["initialized"] = True
                        self._save_state()
                    self.log.info("已重建直播间 %s 动态基线：id=%s", room.get("room_id"), latest["id"])
                    return latest
                last_err = "feed 为空"
            except Exception as e:
                last_err = e
            if i + 1 < attempts:
                time.sleep(wait_seconds)
        raise RuntimeError("重建基线失败：%s" % last_err)

    def test_send_text(self, bot_id, group_id, text):
        cfg = copy.deepcopy(self.store.config)
        g = group_by_id(cfg, group_id)
        if not g or g.get("bot_id") != bot_id:
            raise ValueError("对象不属于所选机器人")
        c = self._client_for(bot_id)
        if not c:
            raise ValueError("机器人不可用")
        return c.send_text(g["openid"], text)

    def test_send_cover(self, bot_id, group_id, room_id):
        cfg = copy.deepcopy(self.store.config)
        g = group_by_id(cfg, group_id)
        room = room_by_id(cfg, room_id)
        if not g or not room or g.get("bot_id") != bot_id or room.get("bot_id") != bot_id:
            raise ValueError("群或直播间与机器人不匹配")
        info = self._room_fetcher(int(room["room_id"]))
        settings = cfg["settings"]
        name = room.get("up_name") or info.get("up_name") or "UP"
        text = self._text_from_template(
            settings["templates"]["open"],
            "【测试】%s 开播啦~\n%s\nhttps://live.bilibili.com/%s" % (
                name, info.get("title") or "", room.get("room_id")),
            name=name, title="（测试）" + (info.get("title") or ""),
            room_id=room.get("room_id"))
        c = self._client_for(bot_id)
        if not c:
            raise ValueError("机器人不可用")
        ok, err = self._send_live_group(c, g, "【测试】\n" + text,
                                        info.get("user_cover") or "", settings)
        if not ok:
            raise err or RuntimeError("发送失败")
        return True

    def _dynamic_for_test(self, dc, room, dyn_id):
        """从 feed 找测试动态；feed 找不到时才回退 detail。

        B 站 detail 接口近期常返回 -352，而动态本身在 feed 中；
        真实轮询也使用 feed，因此测试应优先走同一条数据链路。
        """
        name = room.get("up_name") or "UP"
        wanted = str(dyn_id or "").strip()
        try:
            items = dc.fetch_feed()
        except BiliFeedError as e:
            self.log.warning("测试动态：feed 暂不可用，尝试 detail fallback：%s", e)
            items = []
        parsed = [parse_dynamic(x, default_name=name) for x in items]
        parsed = [p for p in parsed if p.get("id")]
        if not wanted:
            if not parsed:
                raise RuntimeError("该 UP 主最近没有可用的动态")
            return max(parsed, key=lambda p: (p.get("pub_ts", 0), id_key(p)))
        for p in parsed:
            if str(p.get("id")) == wanted:
                return p
        try:
            item = dc.fetch_detail(wanted)
        except Exception as e:
            self.log.warning("dynamic detail fallback failed for %s: %s", wanted, e)
            raise RuntimeError(
                "未在该 UP 主最近的动态中找到 ID %s，B 站详情接口也未返回可用的动态（%s）。"
                "请留空动态 ID 使用最近一条动态。" % (wanted, e)
            ) from e
        d = parse_dynamic(item, default_name=name)
        if not d.get("id"):
            raise RuntimeError("B 站返回了空动态，请稍后重试。")
        return d

    def test_send_dynamic(self, bot_id, group_id, room_id, dyn_id=None):
        cfg = copy.deepcopy(self.store.config)
        g = group_by_id(cfg, group_id)
        room = room_by_id(cfg, room_id)
        if not g or not room or g.get("bot_id") != bot_id:
            raise ValueError("群、直播间与机器人不匹配")
        settings = cfg["settings"]
        dyn = settings["dynamics"]
        uid = int(room.get("dynamic_uid") or room.get("uid") or 0)
        dc = BiliDynamicClient(uid, cookie=dyn.get("bili_cookie") or "",
                               retries=int(dyn.get("feed_retries", 4)),
                               retry_delay=float(dyn.get("retry_delay", 2)), logger=self.log)
        d = self._dynamic_for_test(dc, room, dyn_id)
        kind = "video" if is_video_dynamic(d) else "dynamic"
        text = "【测试】\n" + self._dynamic_message_text(d, settings, kind)
        c = self._client_for(bot_id)
        if not c:
            raise ValueError("机器人不可用")
        tmp = None
        try:
            png = None
            if dyn.get("screenshot", True):
                try:
                    b = self._browser_resolver(settings)
                    if b:
                        png, tmp = shot_mod.render_dynamic_card(
                            d, b, max_images=int(dyn.get("max_images", 4)), logger=self.log)
                except Exception as e:
                    self.log.warning("测试动态卡片截图失败：%s", e)
            if png:
                data = open(png, "rb").read()
                self._send_markdown_notice(
                    c, g["openid"], text, image_data=data,
                    filename="dynamic_%s.png" % d.get("id"), alt="B站动态")
            elif d.get("images"):
                self._send_markdown_notice(
                    c, g["openid"], text, image_url=d["images"][0], alt="B站动态")
            else:
                self._send_caption(c, g["openid"], text)
            return d.get("id") or str(dyn_id)
        except Exception as e:
            self.log.warning("测试动态图文失败，降级纯文字：%s", e)
            self._client_for(bot_id).send_text(g["openid"], plain_caption(text))
            return d.get("id") or str(dyn_id)
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)

    def preview_dynamic(self, room_id, dyn_id, out_png):
        """抓取并解析动态、可选渲染卡片到 out_png；返回 (dynamic, text, png_or_None)。"""
        cfg = copy.deepcopy(self.store.config)
        room = room_by_id(cfg, room_id)
        settings = cfg["settings"]
        dyn = settings["dynamics"]
        uid = int(room.get("dynamic_uid") or room.get("uid") or 0) if room else 0
        dc = BiliDynamicClient(uid or 1, cookie=dyn.get("bili_cookie") or "",
                               retries=int(dyn.get("feed_retries", 4)),
                               retry_delay=float(dyn.get("retry_delay", 2)), logger=self.log)
        d = self._dynamic_for_test(dc, room or {}, dyn_id)
        kind = "video" if is_video_dynamic(d) else "dynamic"
        text = self._dynamic_message_text(d, settings, kind)
        png_out = None
        if dyn.get("screenshot", True):
            b = self._browser_resolver(settings)
            if b:
                tmp = None
                try:
                    png, tmp = shot_mod.render_dynamic_card(
                        d, b, max_images=int(dyn.get("max_images", 4)), logger=self.log)
                    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
                    shutil.copyfile(png, out_png)
                    png_out = out_png
                except Exception as e:
                    self.log.warning("动态预览渲染失败：%s", e)
                finally:
                    if tmp:
                        shutil.rmtree(tmp, ignore_errors=True)
        return d, text, png_out
