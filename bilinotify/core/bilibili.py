# -*- coding: utf-8 -*-
"""B 站直播间信息、动态 feed（WBI 签名）与动态解析。"""
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from .transport import opener, open_api
from datetime import datetime
from http.cookiejar import Cookie, CookieJar
from http.cookies import SimpleCookie

from .logutil import get_logger
from .textsafe import escape_markdown, safe_format, normal_size, limit_caption

BILI_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
             27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
             37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
             22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52]

ACTION_BY_TYPE = {
    "DYNAMIC_TYPE_DRAW": "发布了新动态",
    "DYNAMIC_TYPE_WORD": "发布了新动态",
    "DYNAMIC_TYPE_AV": "发布了新视频",
    "DYNAMIC_TYPE_ARTICLE": "发布了新专栏",
    "DYNAMIC_TYPE_AUDIO": "发布了新音频",
    "DYNAMIC_TYPE_FORWARD": "转发了动态",
}


class BiliError(RuntimeError):
    pass


class BiliFeedError(BiliError):
    """动态 feed 重试耗尽后仍不可用（区别于正常的空列表）。"""


class BiliRisk(BiliError):
    pass


def parse_room_input(text):
    """接受房间号或直播间链接，返回 int 房间号；无效时返回 0。"""
    s = str(text or "").strip()
    if not s:
        return 0
    m = re.search(r"live\.bilibili\.com/(?:h5/)?(\d+)", s)
    if m:
        return int(m.group(1))
    digits = re.sub(r"[^0-9]", "", s)
    return int(digits) if digits else 0


def _open_json(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers=headers or {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://live.bilibili.com/",
    })
    with open_api(req, timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_room_info(room_id, timeout=20, *, profile=True):
    """查询直播间基础信息（含 UP 名，尽力补齐）。"""
    room_id = int(room_id)
    obj = _open_json("https://api.live.bilibili.com/room/v1/Room/get_info?room_id=%s" % room_id, timeout=timeout)
    if obj.get("code") != 0:
        raise BiliError("B 站返回 code=%s msg=%s" % (obj.get("code"), obj.get("message")))
    data = obj.get("data") or {}
    uid = int(data.get("uid") or 0)
    if uid <= 0:
        raise BiliError("直播间不存在或未返回 UID")
    up_name = ""
    face = ""
    try:
        info = fetch_up_info(uid, timeout=timeout) if profile else {}
        up_name = info.get("uname") or ""
        face = info.get("face") or ""
    except Exception:
        pass
    if data.get("live_status") not in (0, 1, 2, "0", "1", "2"):
        raise BiliError("直播状态缺失或无效")
    return {
        "room_id": int(data.get("room_id") or room_id),
        "uid": uid,
        "title": data.get("title") or "",
        "live_status": int(data.get("live_status") or 0),
        "user_cover": data.get("user_cover") or "",
        "live_time": data.get("live_time") or "",
        "up_name": up_name,
        "face": face,
    }


def fetch_up_info(uid, timeout=20):
    obj = _open_json("https://api.live.bilibili.com/live_user/v1/Master/info?uid=%s" % int(uid), timeout=timeout)
    if obj.get("code") != 0:
        raise BiliError("Master info code=%s msg=%s" % (obj.get("code"), obj.get("message")))
    info = ((obj.get("data") or {}).get("info") or {})
    return {"uname": info.get("uname") or "", "face": info.get("face") or "",
            "uid": int(uid)}


def _norm_url(u):
    if not u:
        return ""
    u = str(u)
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[7:]
    return u


def _extract_major(major):
    major = major or {}
    out = {"title": "", "images": [], "jump_url": "", "text": ""}
    mt = major.get("type") or ""
    if mt == "MAJOR_TYPE_DRAW":
        out["images"] = [_norm_url(x.get("src")) for x in
                         (major.get("draw") or {}).get("items") or [] if x.get("src")]
    elif mt == "MAJOR_TYPE_OPUS":
        op = major.get("opus") or {}
        out["images"] = [_norm_url(x.get("url")) for x in op.get("pics") or [] if x.get("url")]
        out["title"] = op.get("title") or ""
        out["text"] = (op.get("summary") or {}).get("text") or ""
    elif mt == "MAJOR_TYPE_ARCHIVE":
        ar = major.get("archive") or {}
        out["title"] = ar.get("title") or ""
        out["images"] = [_norm_url(ar.get("cover"))] if ar.get("cover") else []
        out["jump_url"] = _norm_url(ar.get("jump_url"))
    elif mt == "MAJOR_TYPE_ARTICLE":
        ar = major.get("article") or {}
        out["title"] = ar.get("title") or ""
        covers = ar.get("covers") or []
        out["images"] = [_norm_url(c) for c in covers[:1] if c]
        out["jump_url"] = _norm_url(ar.get("jump_url"))
    elif mt == "MAJOR_TYPE_MUSIC":
        mu = major.get("music") or {}
        out["title"] = mu.get("title") or ""
        out["images"] = [_norm_url(mu.get("cover"))] if mu.get("cover") else []
        out["jump_url"] = _norm_url(mu.get("jump_url"))
    return out


def parse_dynamic(item, default_name="UP"):
    """把 B 站 feed/detail item 规整为通知所需字段。"""
    mods = item.get("modules") or {}
    au = mods.get("module_author") or {}
    dy = mods.get("module_dynamic") or {}
    major = dy.get("major") or {}
    typ = item.get("type") or ""
    text = (dy.get("desc") or {}).get("text") or ""
    info = _extract_major(major)
    if not text:
        text = info.get("text") or ""
    title = info.get("title") or ""
    images = info.get("images") or []
    jump = info.get("jump_url") or ""
    orig = item.get("orig") or dy.get("orig")
    orig_info = None
    if orig:
        om = orig.get("modules") or {}
        oau = om.get("module_author") or {}
        ody = om.get("module_dynamic") or {}
        oi = _extract_major(ody.get("major") or {})
        orig_info = {
            "name": oau.get("name") or "",
            "text": (ody.get("desc") or {}).get("text") or oi.get("text") or "",
            "title": oi.get("title") or "",
            "images": oi.get("images") or [],
            "jump_url": oi.get("jump_url") or "",
        }
    did = str(item.get("id_str") or item.get("id") or "")
    pub_ts = int(au.get("pub_ts") or 0)
    return {
        "id": did,
        "type": typ,
        "major_type": major.get("type") or "",
        "name": au.get("name") or default_name or "UP",
        "face": _norm_url(au.get("face")),
        "pub_ts": pub_ts,
        "pub_time": au.get("pub_time") or "",
        "action": ACTION_BY_TYPE.get(typ, "发布了新动态"),
        "text": text,
        "title": title,
        "images": images,
        "jump_url": jump,
        "link": "https://t.bilibili.com/%s" % did,
        "orig": orig_info,
    }


def is_live_rcmd(p):
    return (p.get("type") == "DYNAMIC_TYPE_LIVE_RCMD"
            or p.get("major_type") == "MAJOR_TYPE_LIVE_RCMD")


def is_video_dynamic(p):
    """B 站投稿视频动态：从普通动态中拆出，归「新视频提醒」。"""
    return (p.get("type") == "DYNAMIC_TYPE_AV"
            or p.get("major_type") == "MAJOR_TYPE_ARCHIVE")


def id_key(p):
    try:
        return int(p["id"])
    except Exception:
        return 0


def dynamic_text(d, template, max_len=900, fallback=None):
    try:
        text = safe_format(template, dict(
            name=d.get("name") or "UP",
            action=d.get("action") or "发布了新动态",
            link=d.get("link") or "",
            id=d.get("id") or "",
            title=d.get("title") or "",
            text=d.get("text") or "",
            jump_url=d.get("jump_url") or "",
        ))
    except Exception:
        text = escape_markdown(fallback) if fallback else ("【动态提醒】\n[%s]%s\n=====\n动态地址：%s" % (
            escape_markdown(d.get("name") or "UP"),
            escape_markdown(d.get("action") or "发布了新动态"), d.get("link") or ""))
    extra = []
    # 模板自己已经引用了该字段时不再重复追加；默认动态模板未包含 title/jump_url。
    if d.get("title") and "{title" not in (template or ""):
        extra.append("【%s】" % escape_markdown(d["title"]))
    if d.get("jump_url") and "{jump_url" not in (template or ""):
        extra.append("视频地址：%s" % d["jump_url"])
    if d.get("type") == "DYNAMIC_TYPE_FORWARD" and d.get("text") and "{text" not in (template or ""):
        extra.append("【动态内容】\n%s" % escape_markdown(d["text"][:200]))
    text = normal_size(text)
    if extra:
        head, sep, tail = text.partition("\n─────\n")
        if sep:
            text = head + "\n" + "\n".join(extra) + sep + tail
        else:
            text = text + "\n" + "\n".join(extra)
    return limit_caption(normal_size(text), max_len)


def video_text(d, template, max_len=900):
    """新视频提醒文案；默认模板已带 title 与 jump_url，不会重复追加。"""
    fallback = "【新视频提醒】\n%s %s\n%s\n视频地址：%s" % (
        d.get("name") or "UP",
        d.get("action") or "发布了新视频",
        d.get("title") or "",
        d.get("jump_url") or d.get("link") or "")
    return dynamic_text(d, template, max_len=max_len, fallback=fallback)


def fmt_duration(start_text):
    """按旧脚本规则计算「X小时Y分钟」。"""
    if not start_text:
        return "未知"
    try:
        start = datetime.strptime(start_text, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return "未知"
    seconds = max(0, int((datetime.now() - start).total_seconds()))
    h, m = seconds // 3600, (seconds % 3600) // 60
    return "%d小时%d分钟" % (h, m)


class BiliDynamicClient:
    """单个 UP 的动态客户端：WBI 签名 + cookie warmup + feed/detail。"""

    def __init__(self, uid, cookie="", retries=4, retry_delay=2.0, logger=None,
                 warmup=True):
        self.uid = int(uid)
        self.cookie = (cookie or "").strip()
        self.retries = max(1, int(retries))
        self.retry_delay = max(0.5, float(retry_delay))
        self.log = logger or get_logger("bilinotify.bili")
        self.jar = CookieJar()
        self.opener = None
        self.login_expired = False
        self.wbi_mixin = None
        self.wbi_ts = 0.0
        self._new_opener(warmup=warmup)

    def _new_opener(self, warmup=True):
        self.jar = CookieJar()
        self.opener = opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.opener.addheaders = [("User-Agent", BILI_UA), ("Referer", "https://www.bilibili.com/")]
        if self.cookie:
            self._install_cookies(self.cookie)
        if warmup:
            try:
                self.opener.open("https://www.bilibili.com/", timeout=20).read()
            except Exception as e:
                self.log.debug("bili warmup failed: %s", e)

    def _install_cookies(self, raw):
        sc = SimpleCookie()
        try:
            sc.load(raw)
        except Exception:
            self.log.warning("bad bili_cookie format, ignored")
            return
        for name, morsel in sc.items():
            c = Cookie(0, name, morsel.value, None, False, ".bilibili.com",
                       True, True, "/", True, True, None, False, None, None, {})
            self.jar.set_cookie(c)

    def refresh(self):
        self.log.info("refreshing bilibili cookies/WBI")
        self.wbi_mixin = None
        self.wbi_ts = 0.0
        self._new_opener()

    def _ensure_wbi(self, force=False):
        if self.wbi_mixin and not force and time.time() - self.wbi_ts < 43200:
            return
        req = urllib.request.Request("https://api.bilibili.com/x/web-interface/nav",
                                     headers={"User-Agent": BILI_UA})
        with self.opener.open(req, timeout=20) as r:
            obj = json.loads(r.read().decode("utf-8"))
        self.login_expired = bool(self.cookie and (obj.get("code") == -101 or (obj.get("data") or {}).get("isLogin") is False))
        wbi = obj["data"]["wbi_img"]
        img = wbi["img_url"].rsplit("/", 1)[-1].split(".")[0]
        sub = wbi["sub_url"].rsplit("/", 1)[-1].split(".")[0]
        self.wbi_mixin = "".join((img + sub)[i] for i in MIXIN_TAB)[:32]
        self.wbi_ts = time.time()

    def _signed(self, path, params):
        self._ensure_wbi()
        params = dict(params)
        params["wts"] = str(int(time.time()))
        filtered = {k: "".join(ch for ch in str(v) if ch not in "!'()*")
                    for k, v in sorted(params.items())}
        q = urllib.parse.urlencode(filtered)
        w = hashlib.md5((q + self.wbi_mixin).encode("utf-8")).hexdigest()
        return "https://api.bilibili.com" + path + "?" + q + "&w_rid=" + w

    def _get_json(self, url, referer):
        req = urllib.request.Request(url, headers={"User-Agent": BILI_UA, "Referer": referer})
        with self.opener.open(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    def fetch_feed(self):
        last = "empty"
        saw_empty = False
        for _ in range(self.retries):
            try:
                url = self._signed("/x/polymer/web-dynamic/v1/feed/space", {
                    "host_mid": str(self.uid),
                    "offset": "",
                    "timezone_offset": "-480",
                    "platform": "web",
                    "features": "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote",
                    "web_location": "333.1387",
                })
                obj = self._get_json(url, "https://space.bilibili.com/%s/dynamic" % self.uid)
                if obj.get("code") != 0:
                    raise BiliError("code=%s msg=%s" % (obj.get("code"), obj.get("message")))
                items = (obj.get("data") or {}).get("items") or []
                if items:
                    return items
                last = "empty items"
                saw_empty = True
            except urllib.error.HTTPError as e:
                if e.code == 412:
                    self.refresh()
                    raise BiliRisk("412 risk control") from None
                last = "HTTP %s" % e.code
            except BiliRisk:
                raise
            except Exception as e:
                last = "%s: %s" % (type(e).__name__, e)
            time.sleep(self.retry_delay)
        self.log.warning("dynamic feed unavailable after %s tries (%s)", self.retries, last)
        if saw_empty:
            # code=0 + items=[] 是正常结果（这个 UP 最近没有动态），不是故障。
            return []
        raise BiliFeedError(last)

    def fetch_detail(self, dyn_id):
        url = self._signed("/x/polymer/web-dynamic/v1/detail", {"id": str(dyn_id)})
        obj = self._get_json(url, "https://t.bilibili.com/%s" % dyn_id)
        if obj.get("code") != 0:
            raise BiliError("detail code=%s msg=%s" % (obj.get("code"), obj.get("message")))
        return (obj.get("data") or {}).get("item") or {}
