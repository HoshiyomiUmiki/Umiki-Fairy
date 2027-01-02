"""User-initiated Bilibili login. Never persist QR keys or refresh tokens."""
import json
import urllib.parse
from .bilibili import BiliDynamicClient, BiliRisk

BASE = "https://passport.bilibili.com/x/passport-login/web/qrcode/"


def request(client, url):
    with client.opener.open(url, timeout=12) as response:
        return json.load(response)


def check(cookie, uid=0):
    try:
        client = BiliDynamicClient(uid, cookie, retries=1, warmup=False)
        nav = request(client, "https://api.bilibili.com/x/web-interface/nav")
        if nav.get("code") == -101 or (nav.get("data") or {}).get("isLogin") is False:
            return False, "登录已失效或 Cookie 不完整，请重新登录。"
        if nav.get("code") != 0 or not nav.get("data", {}).get("isLogin"):
            return False, "暂时无法验证登录，请稍后重试。"
        client.uid = int(uid or nav["data"]["mid"])
        if client.fetch_feed():
            return True, "已登录，动态读取正常。"
        return False, "已登录，但未读取到动态。可手动填写或稍后再试。"
    except BiliRisk:
        return False, "动态接口返回 412，请稍后重试。"
    except Exception:
        return False, "暂时无法验证登录或动态接口，请检查网络后重试。"


class QRLogin:
    def __init__(self):
        self.client = BiliDynamicClient(0, warmup=False)
        self.key = None

    def generate(self):
        data = request(self.client, BASE + "generate")["data"]
        url = data["url"]
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in ("account.bilibili.com", "passport.bilibili.com"):
            raise ValueError("无效登录地址")
        self.key = data["qrcode_key"]
        return url

    def poll(self, uid):
        result = request(self.client, BASE + "poll?" + urllib.parse.urlencode({"qrcode_key": self.key}))
        data = result["data"]
        code = data["code"]
        if code in (86101, 86090):
            return True, "等待扫码" if code == 86101 else "请在手机上确认登录", ""
        if code != 0:
            return False, "二维码失效，请关闭后重新扫码。", ""
        cookie = "; ".join(c.name + "=" + c.value for c in self.client.jar
                           if c.name in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5")
                           and c.domain.lstrip(".") in ("bilibili.com", "passport.bilibili.com"))
        if "SESSDATA=" not in cookie:
            return False, "无法取得登录状态，请手动填写。", ""
        ok, message = check(cookie, uid)
        return False, message, cookie if ok else ""
