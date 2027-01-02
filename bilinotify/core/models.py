# -*- coding: utf-8 -*-
"""配置 / 状态的数据结构、默认值与校验（不依赖 Qt）。"""
import copy
import string
import time
import uuid

SCHEMA_VERSION = 1

DEFAULT_TEMPLATES = {
    "open": "【开播提醒】{name} 开播啦~\n{title}\nhttps://live.bilibili.com/{room_id}",
    "close": "【下播提醒】{name} 下播啦！\n直播时长：{duration}",
    "dynamic": "【动态提醒】\n[{name}]{action}\n=====\n动态地址：{link}",
    "video": "【新视频提醒】\n{name} {action}\n{title}\n视频地址：{jump_url}",
}

ALLOWED_TEMPLATE_FIELDS = {
    "open": {"name", "title", "room_id"},
    "close": {"name", "duration"},
    "dynamic": {"name", "action", "link", "id", "title", "text", "jump_url"},
    "video": {"name", "action", "link", "id", "title", "text", "jump_url"},
}

AT_ALL_KINDS = ("open", "dynamic", "video")


def default_at_all_settings():
    """三类通知的全局 @全体默认值，默认全部关闭。"""
    return {"open": False, "dynamic": False, "video": False}


def default_room_at_all():
    """直播间覆盖值：None=跟随全局，True/False=强制开关。"""
    return {kind: None for kind in AT_ALL_KINDS}


def effective_at_all(settings, room, kind):
    """解析某一类通知最终是否 @全体：直播间覆盖优先于全局默认。"""
    if kind not in AT_ALL_KINDS:
        return False
    override = ((room or {}).get("at_all") or {}).get(kind)
    if override is None:
        override = ((settings or {}).get("at_all") or {}).get(kind, False)
    return bool(override)


def default_dynamics_settings():
    return {
        "feed_retries": 4,
        "retry_delay": 2,
        "backoff_on_412": 600,
        "bili_cookie": "",
        "max_images": 4,
        "max_per_cycle": 5,
        "screenshot": True,
        "skip_live_rcmd": True,
    }


def default_config():
    return {
        "schema_version": SCHEMA_VERSION,
        "onboarding_done": False,
        "settings": {
            "notify_close": True,
            "poll_interval": 10,
            "dynamic_poll_interval": 60,
            "combine_media_text": True,
            "send_cover": True,
            "browser": {"provider": "", "path": ""},
            "autostart": False,
            "start_minimized": True,
            "minimize_to_tray": True,
            "at_all": default_at_all_settings(),
            "templates": dict(DEFAULT_TEMPLATES),
            "dynamics": default_dynamics_settings(),
        },
        "bots": [],
        "groups": [],
        "rooms": [],
    }


def default_state():
    return {"version": 1, "rooms": {}, "at_all_usage": {}}


def default_room_state():
    return {
        "live_status": None,
        "started_at": "",
        "last_title": "",
        "last_notify_ts": 0,
        "last_notify_kind": "",
        "dynamics": {"last_pub_ts": 0, "last_id": "", "initialized": False},
        "pending": [],
    }


def onboarding_needed(config):
    """首次引导标记 onboarding_done 在配置顶层，不在 settings 里。"""
    return not bool((config or {}).get("onboarding_done", False))


def new_id(prefix="id"):
    return "%s_%s" % (prefix, uuid.uuid4().hex[:12])


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _merge_defaults(dst, defaults):
    if not isinstance(dst, dict):
        dst = {}
    for k, v in defaults.items():
        if k not in dst:
            dst[k] = copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge_defaults(dst[k], v)
    return dst


def normalize_config(cfg):
    """把磁盘/旧版配置补齐为当前结构（保留未知字段）。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    _merge_defaults(cfg, default_config())
    cfg["settings"]["browser"] = _merge_defaults(
        cfg["settings"].get("browser"), default_config()["settings"]["browser"])
    cfg["settings"]["templates"] = _merge_defaults(
        cfg["settings"].get("templates"), DEFAULT_TEMPLATES)
    cfg["settings"]["dynamics"] = _merge_defaults(
        cfg["settings"].get("dynamics"), default_dynamics_settings())
    cfg["settings"]["at_all"] = _merge_defaults(
        cfg["settings"].get("at_all"), default_at_all_settings())
    cfg.setdefault("bots", [])
    cfg.setdefault("groups", [])
    cfg.setdefault("rooms", [])
    for b in cfg["bots"]:
        b.setdefault("enabled", True)
        b.setdefault("owner_qq", "")
        b.setdefault("bot_id", "")
        b.setdefault("username", "")
        b.setdefault("avatar", "")
        b.setdefault("share_url", "")
    for g in cfg["groups"]:
        g.setdefault("enabled", True)
        g.setdefault("last_seen", "")
        g.setdefault("name", "")
    for r in cfg["rooms"]:
        r.setdefault("all_groups", True)
        r.setdefault("group_ids", [])
        r.setdefault("enable_live", True)
        r.setdefault("enable_close", None if r["enable_live"] else False)
        r.setdefault("enable_dynamics", True)
        if "enable_videos" not in r:
            # 旧配置没有视频开关：继承原本的动态开关，避免关闭过动态的直播间
            # 在升级后突然开始推送视频通知。
            r["enable_videos"] = bool(r.get("enable_dynamics", True))
        r["at_all"] = _merge_defaults(r.get("at_all"), default_room_at_all())
        r.setdefault("enabled", True)
        r.setdefault("up_name", "")
        r.setdefault("dynamic_uid", r.get("uid", 0))
    return cfg


def normalize_state(state):
    state = state if isinstance(state, dict) else {}
    state.setdefault("version", 1)
    if not isinstance(state.get("rooms"), dict):
        state["rooms"] = {}
    if not isinstance(state.get("at_all_usage"), dict):
        state["at_all_usage"] = {}
    for rs in state["rooms"].values():
        if not isinstance(rs, dict):
            continue
        _merge_defaults(rs, default_room_state())
        if not isinstance(rs.get("dynamics"), dict):
            rs["dynamics"] = default_room_state()["dynamics"]
        if not isinstance(rs.get("pending"), list):
            rs["pending"] = []
    return state


def room_state(state, room_id):
    rooms = state.setdefault("rooms", {})
    rs = rooms.get(room_id)
    if not isinstance(rs, dict):
        rs = default_room_state()
        rooms[room_id] = rs
    _merge_defaults(rs, default_room_state())
    return rs


def _template_fields(template):
    fields = set()
    try:
        for _, field, _, _ in string.Formatter().parse(template):
            if field is None:
                continue
            fields.add(field.split(".", 1)[0].split("[", 1)[0])
    except Exception as e:
        raise ValueError("模板语法错误：%s" % e)
    return fields


SAMPLE_TEMPLATE_VALUES = {
    "open": {"name": "UP", "title": "直播标题", "room_id": 12345},
    "close": {"name": "UP", "duration": "1小时2分钟"},
    "dynamic": {"name": "UP", "action": "发布了新动态", "link": "https://t.bilibili.com/1",
                "id": "1", "title": "标题", "text": "内容",
                "jump_url": "https://www.bilibili.com/video/BV1xx"},
    "video": {"name": "UP", "action": "发布了新视频", "link": "https://t.bilibili.com/1",
              "id": "1", "title": "视频标题", "text": "视频简介",
              "jump_url": "https://www.bilibili.com/video/BV1xx"},
}


def validate_template(kind, template):
    if not isinstance(template, str) or not template.strip():
        return "%s 模板不能为空" % kind
    try:
        fields = _template_fields(template)
    except ValueError as e:
        return "%s 模板：%s" % (kind, e)
    extra = fields - ALLOWED_TEMPLATE_FIELDS[kind]
    if extra:
        return "%s 模板包含未知占位符：%s（可用：%s）" % (
            kind, ", ".join(sorted(extra)), ", ".join(sorted(ALLOWED_TEMPLATE_FIELDS[kind])))
    try:
        template.format(**SAMPLE_TEMPLATE_VALUES[kind])
    except Exception as e:
        return "%s 模板格式错误：%s" % (kind, e)
    return ""


def validate_config(cfg):
    """返回错误信息列表；空列表表示合法。"""
    errors = []
    s = cfg.get("settings") or {}
    try:
        if not (5 <= int(s.get("poll_interval", 10)) <= 3600):
            errors.append("直播轮询间隔应在 5～3600 秒之间")
    except Exception:
        errors.append("直播轮询间隔必须是整数")
    try:
        if not (30 <= int(s.get("dynamic_poll_interval", 60)) <= 3600):
            errors.append("动态轮询间隔应在 30～3600 秒之间")
    except Exception:
        errors.append("动态轮询间隔必须是整数")
    for k, name in (("open", "开播"), ("close", "下播"), ("dynamic", "动态"), ("video", "新视频")):
        err = validate_template(k, (s.get("templates") or {}).get(k, ""))
        if err:
            errors.append(err.replace(k, name, 1))
    at_all = s.get("at_all") or {}
    for kind, label in (("open", "开播"), ("dynamic", "动态"), ("video", "新视频")):
        if not isinstance(at_all.get(kind, False), bool):
            errors.append("全局「%s提醒 @全体成员」开关必须是 true/false" % label)
    dyn = s.get("dynamics") or {}
    try:
        if not (1 <= int(dyn.get("feed_retries", 4)) <= 10):
            errors.append("动态 feed 重试次数应在 1～10 之间")
        if not (0.5 <= float(dyn.get("retry_delay", 2)) <= 30):
            errors.append("动态重试间隔应在 0.5～30 秒之间")
        if not (60 <= int(dyn.get("backoff_on_412", 600)) <= 7200):
            errors.append("412 退避应在 60～7200 秒之间")
        if not (1 <= int(dyn.get("max_images", 4)) <= 9):
            errors.append("卡片最多图片数应在 1～9 之间")
        if not (1 <= int(dyn.get("max_per_cycle", 5)) <= 20):
            errors.append("每轮最多发送动态数应在 1～20 之间")
    except Exception:
        errors.append("动态参数必须是数字")
    browser = s.get("browser") or {}
    if browser.get("provider", "") not in ("", "chrome", "edge", "firefox"):
        errors.append("未知浏览器类型")

    bot_ids = set()
    for b in cfg.get("bots", []):
        bid = b.get("id") or ""
        if not bid:
            errors.append("机器人缺少 id")
        elif bid in bot_ids:
            errors.append("机器人 id 重复：%s" % bid)
        bot_ids.add(bid)
        if not str(b.get("appid", "")).strip():
            errors.append("机器人「%s」缺少 AppID" % (b.get("name") or bid))
        elif not str(b.get("appid", "")).strip().isdigit():
            errors.append("机器人「%s」的 AppID 应为数字" % (b.get("name") or bid))
        if not b.get("secret_dpapi"):
            errors.append("机器人「%s」缺少 AppSecret" % (b.get("name") or bid))

    group_by_id = {}
    for g in cfg.get("groups", []):
        gid = g.get("id") or ""
        if not gid:
            errors.append("群组缺少 id")
        elif gid in group_by_id:
            errors.append("群组 id 重复：%s" % gid)
        group_by_id[gid] = g
        if g.get("bot_id") not in bot_ids:
            errors.append("群组「%s」绑定了不存在的机器人" % (g.get("name") or gid))
        if not str(g.get("openid", "")).strip():
            errors.append("群组「%s」缺少 group_openid" % (g.get("name") or gid))

    room_ids = set()
    room_keys = set()
    for r in cfg.get("rooms", []):
        rid = r.get("id") or ""
        name = r.get("up_name") or ("房间 %s" % r.get("room_id"))
        if not rid:
            errors.append("直播间缺少 id")
        elif rid in room_ids:
            errors.append("直播间 id 重复：%s" % rid)
        room_ids.add(rid)
        try:
            rk = int(r.get("room_id", 0))
            if rk <= 0:
                raise ValueError
        except Exception:
            errors.append("直播间「%s」的房间号无效" % name)
            rk = 0
        if rk and rk in room_keys:
            errors.append("直播间房间号重复：%s" % rk)
        room_keys.add(rk)
        if r.get("bot_id") not in bot_ids:
            errors.append("直播间「%s」绑定了不存在的机器人" % name)
        if not r.get("all_groups", True):
            gids = r.get("group_ids") or []
            if not gids:
                errors.append("直播间「%s」未选择接收对象" % name)
            for gid in gids:
                g = group_by_id.get(gid)
                if not g:
                    errors.append("直播间「%s」引用了不存在的接收对象" % name)
                elif g.get("bot_id") != r.get("bot_id"):
                    errors.append("直播间「%s」选择的对象不属于负责机器人" % name)
        if r.get("enable_dynamics") and int(r.get("dynamic_uid") or 0) <= 0:
            errors.append("直播间「%s」未设置动态 UID" % name)
        if r.get("enable_videos") and int(r.get("dynamic_uid") or 0) <= 0:
            errors.append("直播间「%s」未设置视频动态 UID" % name)
        for kind, label in (("open", "开播"), ("dynamic", "动态"), ("video", "新视频")):
            val = (r.get("at_all") or {}).get(kind)
            if val is not None and not isinstance(val, bool):
                errors.append("直播间「%s」的「%s提醒 @全体成员」覆盖值必须是 跟随全局/开启/关闭" %
                              (name, label))
    return errors


def bot_by_id(cfg, bot_id):
    for b in cfg.get("bots", []):
        if b.get("id") == bot_id:
            return b
    return None


def room_by_id(cfg, room_id):
    for r in cfg.get("rooms", []):
        if r.get("id") == room_id:
            return r
    return None


def group_by_id(cfg, group_id):
    for g in cfg.get("groups", []):
        if g.get("id") == group_id:
            return g
    return None


def close_enabled(cfg, room):
    override = room.get("enable_close", None if room.get("enable_live", True) else False)
    return cfg["settings"].get("notify_close", True) if override is None else override


def target_groups(cfg, room):
    """按机器人筛选接收对象。全部群模式不包含个人，个人须明确勾选。"""
    bid = room.get("bot_id")
    groups = [g for g in cfg.get("groups", [])
              if g.get("bot_id") == bid and g.get("enabled", True) and g.get("openid")]
    if room.get("all_groups", True):
        return [g for g in groups if not g["openid"].startswith("c2c:")]
    wanted = set(room.get("group_ids") or [])
    return [g for g in groups if g.get("id") in wanted]


def active_rooms(cfg):
    bots = {b.get("id") for b in cfg.get("bots", []) if b.get("enabled", True)}
    return [r for r in cfg.get("rooms", [])
            if r.get("enabled", True) and r.get("bot_id") in bots]
