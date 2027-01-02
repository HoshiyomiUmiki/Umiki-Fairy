# -*- coding: utf-8 -*-
"""QQ 官方机器人 API 客户端（每 bot 独立 token / msg_seq）。"""
from . import transport
import base64
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from .transport import open_api
from .jobs import checkpoint

from .logutil import get_logger

API = "https://api.bot.qq.com"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
UA = "Umiki-Fairy/1.3.0"
MEDIA_IMAGE_LIMIT = 10 * 1024 * 1024
MEDIA_CONTENT_TYPE_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


def detect_image_type(data):
    """根据文件头识别官方素材管理支持的四种图片类型。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class QQError(RuntimeError):
    pass


class TransientError(QQError):
    """DNS / 连接 / 超时类错误，可安全重试。"""


class QQHTTPError(QQError):
    def __init__(self, status, url, detail, code=None, message=None):
        self.status = status
        self.url = url
        self.detail = detail
        self.code = code
        self.message = message or ""
        msg = "HTTP %s %s" % (status, url)
        if code is not None:
            msg += " code=%s" % code
        if self.message:
            msg += " %s" % self.message
        elif detail:
            msg += " %s" % detail[:500]
        super().__init__(msg)


class TransientHTTPError(QQHTTPError, TransientError):
    """可重试的 HTTP 状态（限流/服务端临时错误/请求超时）。"""


RETRYABLE_HTTP_STATUSES = frozenset((408, 425, 429, 500, 502, 503, 504))


def friendly_hint(exc):
    """把常见 QQ API 错误翻译成用户能照着做的提示。"""
    if isinstance(exc, QQHTTPError):
        code = str(exc.code or "")
        msg = exc.message or exc.detail or ""
        if code == "40034105" or "主动消息" in msg:
            return ("该群未开启「机器人主动在群聊内发言」。请群主打开 QQ 群设置 → "
                    "聊天信息 → 群机器人 → 本机器人 → 管理，开启主动发言权限（消息范围选"
                    "「获取群内全部消息」）。被动回复不受此限制。")
        if exc.status in (401, 403):
            return "凭据被拒绝：请检查 AppID / AppSecret 是否正确、机器人是否仍在应用内启用。"
        if exc.status == 404:
            return "接口或群不存在：请确认群 openid 属于当前机器人，必要时重新捕获。"
        if exc.status == 429:
            return "请求过于频繁，请稍后再试，或调大轮询间隔。"
        if code in ("40035001", "40035002", "40035007"):
            return "官方素材图片上传失败（格式/大小/数量限制）：可稍后重试，或使用普通图文消息。"
        return "QQ API 返回错误：%s" % (msg or exc.status)
    if isinstance(exc, TransientError):
        return "网络暂时不可用（DNS/连接/超时），稍后会自动重试。"
    return str(exc) or exc.__class__.__name__


def http_json(url, method="GET", body=None, token=None, appid=None,
              timeout=20, extra_headers=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", UA)
    if token:
        req.add_header("Authorization", "QQBot " + token)
        if appid:
            req.add_header("X-Union-Appid", str(appid))
    if extra_headers:
        for k, v in extra_headers.items():
            req.add_header(k, v)
    try:
        checkpoint()
        with open_api(req, timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        e.close()
        code = message = None
        try:
            obj = json.loads(detail)
            code = obj.get("code")
            message = obj.get("message") or obj.get("msg")
        except Exception:
            pass
        cls = TransientHTTPError if e.code in RETRYABLE_HTTP_STATUSES else QQHTTPError
        raise cls(e.code, url, detail, code=code, message=message) from None
    except urllib.error.URLError as e:
        raise TransientError("URLError %s: %s" % (url, e.reason)) from None
    except (TimeoutError, ConnectionError, OSError) as e:
        raise TransientError("NETWORK %s: %s" % (url, e)) from None
    except json.JSONDecodeError as e:
        raise QQError("接口返回了无法解析的 JSON：%s" % e) from None


def retry_qq(desc, fn, attempts=3, delay=1.0, logger=None):
    """只重试 TransientError；HTTP 业务错误立即抛出。"""
    log = logger or get_logger("bilinotify.qq")
    for i in range(attempts):
        try:
            return fn()
        except TransientError as e:
            if i + 1 >= attempts:
                raise
            wait = delay * (2 ** i)
            log.warning("%s 临时失败（%s），%.1fs 后重试 %d/%d",
                        desc, e, wait, i + 1, attempts - 1)
            time.sleep(wait)
    raise AssertionError("unreachable")


def recipient_path(openid, resource):
    from urllib.parse import quote
    personal = openid.startswith("c2c:")
    identifier = openid[4:] if personal else openid
    if not identifier or identifier in (".", ".."):
        raise ValueError("接收者标识无效")
    return "/v2/%s/%s/%s" % ("users" if personal else "groups", quote(identifier, safe=""), resource)


class QQClient:
    """一个官方机器人 = 一个 QQClient。token 与 msg_seq 不跨 bot 共享。"""

    def __init__(self, bot_id, appid, secret, logger=None, timeout=20):
        self.bot_id = bot_id
        self.appid = str(appid)
        self.secret = secret
        self.timeout = timeout
        self.log = logger or get_logger("bilinotify.qq")
        self._token = None
        self._expires_at = 0.0
        self._token_lock = threading.RLock()
        self._seq_lock = threading.Lock()
        self._seq = int(time.time() * 1000) % 2147483647

    # ---------------- token ----------------
    def token(self, force=False):
        with self._token_lock:
            if not force and self._token and time.time() < self._expires_at - 120:
                return self._token
            r = None
            for attempt in range(3):
                try:
                    r = http_json(TOKEN_URL, "POST",
                                  {"appId": self.appid, "clientSecret": self.secret},
                                  timeout=self.timeout)
                    break
                except TransientError as e:
                    if attempt >= 2:
                        raise
                    wait = 1.0 * (2 ** attempt)
                    self.log.warning("机器人「%s」access_token 刷新临时失败（%s），%.1fs 后重试",
                                     self.bot_id, e, wait)
                    time.sleep(wait)
            if not isinstance(r, dict) or not r.get("access_token"):
                raise QQError("获取 access_token 失败：%r" % (r,))
            self._token = r["access_token"]
            try:
                expires_in = int(r.get("expires_in", 7200))
            except Exception:
                expires_in = 7200
            self._expires_at = time.time() + expires_in
            self.log.info("机器人 %s access_token 已刷新（%ss）", self.appid, expires_in)
            return self._token

    # ---------------- seq / API ----------------
    def next_seq(self):
        with self._seq_lock:
            self._seq += 1
            if self._seq >= 2147483647:
                self._seq = 1
            return self._seq

    def api(self, path, method="POST", body=None, timeout=None, extra_headers=None):
        url = API + path
        timeout = timeout or self.timeout
        last_err = None
        for attempt in range(2):
            tok = self.token(force=attempt > 0)
            try:
                return http_json(url, method, body, token=tok, appid=self.appid,
                                 timeout=timeout, extra_headers=extra_headers)
            except QQHTTPError as e:
                last_err = e
                if attempt == 0 and e.status == 401:
                    self.log.warning("机器人 %s API 401，强制刷新 token 后重试", self.appid)
                    continue
                raise
        raise last_err

    # ---------------- 基础查询 ----------------
    def get_me(self):
        return self.api("/users/@me", "GET")

    def gateway(self):
        return self.api("/gateway", "GET")

    # ---------------- 消息 ----------------
    def send_text(self, openid, content):
        return self.api(recipient_path(openid, "messages"), "POST", {
            "content": content,
            "msg_type": 0,
            "msg_seq": self.next_seq(),
        })

    def send_markdown(self, openid, content):
        """发送 Markdown 消息（msg_type=2）。仅用于需要 @全体 的图文合并路径。"""
        return self.api(recipient_path(openid, "messages"), "POST", {
            "msg_type": 2,
            "markdown": {"content": content},
            "msg_seq": self.next_seq(),
        })

    def _upload_url(self, openid, image_url):
        r = self.api(recipient_path(openid, "files"), "POST", {
            "file_type": 1,
            "url": image_url,
            "srv_send_msg": False,
        })
        file_info = (r or {}).get("file_info")
        if not file_info:
            raise QQError("上传封面失败：响应中没有 file_info")
        return file_info

    def _upload_data(self, openid, data, filename):
        if len(data) > 4 * 1024 * 1024:
            raise QQError("图片过大（%s 字节，上限 4MB）" % len(data))
        r = self.api(recipient_path(openid, "files"), "POST", {
            "file_type": 1,
            "file_name": filename,
            "file_data": base64.b64encode(data).decode("ascii"),
            "srv_send_msg": False,
        }, timeout=max(self.timeout, 60))
        file_info = (r or {}).get("file_info")
        if not file_info:
            raise QQError("上传图片失败：响应中没有 file_info")
        return file_info

    def _send_media(self, openid, file_info):
        """msg_type=7 只读取 media 字段；文字必须另用 send_text 或 send_markdown。"""
        return self.api(recipient_path(openid, "messages"), "POST", {
            "msg_type": 7,
            "media": {"file_info": file_info},
            "msg_seq": self.next_seq(),
        })

    def send_cover(self, openid, image_url):
        return self._send_media(openid, self._upload_url(openid, image_url))

    def send_image_data(self, openid, data, filename):
        return self._send_media(openid, self._upload_data(openid, data, filename))

    # ---------------- 素材管理（Markdown 图片） ----------------
    def _media_put(self, presigned_url, data, content_type):
        """把图片二进制 PUT 到预签名 URL（该请求不携带 QQBot 鉴权头）。"""
        req = urllib.request.Request(presigned_url, data=data, method="PUT")
        req.add_header("Content-Type", content_type)
        req.add_header("Content-Length", str(len(data)))
        req.add_header("User-Agent", UA)
        try:
            with transport.open_other(req, timeout=max(self.timeout, 60)) as r:
                r.read()
                return r.headers.get("ETag", "")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            cls = TransientHTTPError if e.code in RETRYABLE_HTTP_STATUSES else QQHTTPError
            raise cls(e.code, presigned_url, detail,
                      message="素材预签名 URL 上传失败") from None
        except urllib.error.URLError as e:
            raise TransientError("素材上传 URLError：%s" % (e.reason,)) from None
        except (TimeoutError, ConnectionError, OSError) as e:
            raise TransientError("素材上传网络错误：%s" % (e,)) from None

    def upload_media_image(self, data, filename="image.png", content_type=None):
        """上传一张 Markdown 素材图片，返回 {image_id,url,ttl,preview_url}。

        prepare -> PUT 预签名 URL -> complete。单张上限 10MB；每 bot 上限 100 张。
        """
        if not data:
            raise QQError("素材图片为空")
        if len(data) > MEDIA_IMAGE_LIMIT:
            raise QQError("素材图片过大（%s 字节，上限 10MB）" % len(data))
        content_type = content_type or detect_image_type(data)
        if content_type not in MEDIA_CONTENT_TYPE_EXT:
            raise QQError("不支持的素材图片格式：%s（仅 png/jpeg/gif/webp）" % (content_type or "未知"))
        # 官方要求扩展名与 Content-Type 一致；调用方给错扩展名时自动纠正。
        want_ext = MEDIA_CONTENT_TYPE_EXT[content_type]
        stem, _ext = os.path.splitext(filename or "image")
        filename = (stem or "image") + want_ext
        md5 = hashlib.md5(data).hexdigest()
        sha1 = hashlib.sha1(data).hexdigest()
        prep = self.api("/v2/media-images/prepare", "POST", {
            "file_name": filename,
            "file_size": len(data),
            "content_type": content_type,
            "md5": md5,
            "sha1": sha1,
        }, timeout=max(self.timeout, 60))
        if not isinstance(prep, dict) or not prep.get("upload_id") or not prep.get("presigned_url"):
            raise QQError("素材上传 prepare 响应异常：%r" % (prep,))
        etag = (self._media_put(prep["presigned_url"], data, content_type) or "").strip('"')
        if etag and etag.lower() != md5.lower():
            raise QQError("素材上传后 ETag 与本地 MD5 不一致")
        done = self.api("/v2/media-images/complete", "POST", {
            "upload_id": prep["upload_id"],
            "md5": md5,
        }, timeout=max(self.timeout, 60))
        if not isinstance(done, dict) or not done.get("image_id") or not done.get("url"):
            raise QQError("素材上传 complete 响应异常：%r" % (done,))
        return done

    def delete_media_image(self, image_id):
        """删除已上传素材，释放 100 张额度（失败不影响已发送消息）。"""
        if not image_id:
            return {}
        path = "/v2/media-images/%s/delete" % urllib.parse.quote(str(image_id), safe="")
        return self.api(path, "DELETE")

    # ---------------- 验证 ----------------
    def verify(self):
        """验证 token + 获取机器人资料；返回 /users/@me 响应。"""
        self.token(force=True)
        me = self.get_me()
        if not isinstance(me, dict) or not me.get("id"):
            raise QQError("机器人资料响应异常：%r" % (me,))
        return me

    def test_send_text(self, openid, content="【测试】海月Fairy 连接测试"):
        return self.send_text(openid, content)
