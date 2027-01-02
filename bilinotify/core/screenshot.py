# -*- coding: utf-8 -*-
"""动态卡片 HTML、浏览器无头截图与裁剪。"""
import html
import threading
from pathlib import Path
from .jobs import checkpoint
import os
import shutil
import tempfile
import time
from datetime import datetime

from . import browser as browser_mod
from .logutil import get_logger
from .paths import temp_dir


def build_card_html(d, max_images=4):
    def e(x):
        return html.escape(str(x or ""))

    parts = []
    for u in (d.get("images") or [])[:max_images]:
        parts.append('<img class="img" src="%s" referrerpolicy="no-referrer">' % e(u))
    imgs = "".join(parts)
    title = '<div class="title">%s</div>' % e(d["title"]) if d.get("title") else ""
    text = ('<div class="text">%s</div>' % e(d.get("text")).replace("\n", "<br>")
            if d.get("text") else "")
    orig_html = ""
    o = d.get("orig")
    if o:
        oimgs = "".join(
            '<img class="oimg" src="%s" referrerpolicy="no-referrer">' % e(u)
            for u in (o.get("images") or [])[:2])
        otitle = '<div class="otitle">%s</div>' % e(o["title"]) if o.get("title") else ""
        otext = ('<div class="otext">%s</div>' % e(o.get("text")).replace("\n", "<br>")
                 if o.get("text") else "")
        orig_html = ('<div class="orig"><div class="oname">@%s</div>%s%s%s</div>'
                     % (e(o.get("name")), otitle, otext, oimgs))
    tpl = """<!doctype html>
<html><head><meta charset="utf-8">
<style>
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:#f4f5f7;}
body{font-family:"Microsoft YaHei","Segoe UI",Arial,sans-serif;color:#222;}
.card{width:720px;min-height:1400px;background:#fff;padding:28px 30px;}
.head{display:flex;align-items:center;gap:16px;margin-bottom:16px;}
.avatar{width:60px;height:60px;border-radius:50%;object-fit:cover;background:#eee;}
.name{font-size:18px;font-weight:400;}
.sub{font-size:14px;color:#888;margin-top:4px;}
.action{font-size:15px;color:#555;margin-top:2px;}
.text{font-size:18px;line-height:1.7;margin:12px 0;word-break:break-word;}
.title{font-size:18px;font-weight:400;margin:10px 0;}
.img{width:100%;max-height:380px;object-fit:contain;border-radius:10px;margin-top:10px;background:#f2f2f2;}
.orig{border-left:4px solid #e5e7eb;padding:8px 0 4px 14px;margin:14px 0;color:#444;}
.oname{font-size:15px;font-weight:400;color:#555;margin-bottom:6px;}
.otext{font-size:15px;line-height:1.6;margin-bottom:6px;}
.otitle{font-size:15px;font-weight:400;margin-bottom:6px;}
.oimg{width:100%;max-height:240px;object-fit:contain;border-radius:8px;margin-top:6px;background:#f2f2f2;}
.link{font-size:14px;color:#00a1d6;margin-top:20px;word-break:break-all;}
a{color:#00a1d6;text-decoration:none;}
</style></head>
<body><div class="card">
<div class="head">
{{AVATAR}}
<div><div class="name">{{NAME}}</div><div class="sub">{{SUB}}</div><div class="action">{{ACTION}}</div></div>
</div>
{{TEXT}}
{{TITLE}}
{{IMGS}}
{{ORIG}}
<div class="link">动态地址：<a href="{{LINK}}">{{LINK}}</a></div>
</div></body></html>"""
    avatar = ('<img class="avatar" src="%s" referrerpolicy="no-referrer">' % e(d.get("face"))
              if d.get("face") else '<div class="avatar"></div>')
    return (tpl.replace("{{AVATAR}}", avatar)
            .replace("{{NAME}}", e(d.get("name")))
            .replace("{{SUB}}", e(d.get("pub_time") or datetime.now().strftime("%Y-%m-%d %H:%M")))
            .replace("{{ACTION}}", e(d.get("action")))
            .replace("{{TEXT}}", text)
            .replace("{{TITLE}}", title)
            .replace("{{IMGS}}", imgs)
            .replace("{{ORIG}}", orig_html)
            .replace("{{LINK}}", e(d.get("link"))))


def crop_whitespace(png_path):
    try:
        from PIL import Image
        with Image.open(png_path) as src:
            if src.width * src.height > 16000000:
                return png_path
            im = src.convert("RGB")
        w, h = im.size
        px = im.load()
        last = -1
        for y in range(h - 1, -1, -1):
            for x in range(0, w, 3):
                r, g, b = px[x, y]
                if r < 250 or g < 250 or b < 250:
                    last = y
                    break
            if last >= 0:
                break
        if 0 < last < h - 1:
            im = im.crop((0, 0, w, min(h, last + 28)))
            im.save(png_path, optimize=True)
    except Exception:
        pass
    return png_path


_render_lock = threading.Lock()
_cards = {}


def render_dynamic_card(d, browser, max_images=4, timeout=90, logger=None):
    with _render_lock:
        checkpoint()
        last = None
        for candidate in candidates(browser):
            checkpoint()
            try:
                result = _render(d, candidate, max_images, timeout, logger)
                remember(candidate, True)
                return result
            except (browser_mod.BrowserError, OSError) as exc:
                last = exc
                remember(candidate, False)
                get_logger("bilinotify.screenshot").warning("截图失败，尝试其他浏览器：%s", candidate.get("name"))
        raise browser_mod.BrowserError(str(last or "未找到可用浏览器"))


_bad_until = {}
last_browser = ""


def remember(candidate, success):
    global last_browser
    if success:
        last_browser = candidate.get("name") or candidate["provider"]
        _bad_until.pop(candidate["path"], None)
    else:
        last_browser = "截图失败，使用备用消息"
        _bad_until[candidate["path"]] = time.monotonic() + 600


def candidates(first):
    seen = set()
    delayed = []
    def choices():
        if first:
            yield first
        yield from browser_mod.detect_browsers(with_version=False)
    for item in choices():
        path = item["path"]
        if path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        if time.monotonic() < _bad_until.get(path, 0):
            delayed.append(item)
        else:
            yield item
    yield from delayed


def _render(d, browser, max_images, timeout, logger):
    """渲染动态卡片；返回 (png_path, tmp_dir)。没有可用浏览器时抛 BrowserError。"""
    log = logger or get_logger("bilinotify.screenshot")
    if not browser or not browser.get("path") or not os.path.isfile(browser["path"]):
        raise browser_mod.BrowserError("未找到可用浏览器，已跳过卡片截图")
    base = temp_dir()
    os.makedirs(base, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="dyn_card_", dir=base)
    try:
        html_path = os.path.join(tmp, "card.html")
        png_path = os.path.join(tmp, "card.png")
        page = build_card_html(d, max_images=max_images)
        key = (browser["path"], page)
        now = time.monotonic()
        for old in list(_cards):
            if _cards[old][0] <= now:
                del _cards[old]
        if key in _cards:
            Path(png_path).write_bytes(_cards[key][1])
            return png_path, tmp
        Path(html_path).write_text(page, encoding="utf8")
        browser_mod.run_browser_screenshot(
            browser["provider"], browser["path"], html_path, png_path,
            os.path.join(tmp, "profile"), width=720, height=1400,
            timeout=timeout, logger=log)
        crop_whitespace(png_path)
        if os.path.getsize(png_path) > 10 * 1024**2:
            raise browser_mod.BrowserError("截图过大，已切换为备用消息")
        if os.path.getsize(png_path) <= 1024**2:
            if len(_cards) >= 3:
                del _cards[next(iter(_cards))]
            _cards[key] = (time.monotonic() + 120, Path(png_path).read_bytes())
        return png_path, tmp
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def test_browser_screenshot(browser, out_path, timeout=40, logger=None):
    with _render_lock:
        return _test_browser(browser, out_path, timeout, logger)


def _test_browser(browser, out_path, timeout, logger):
    """用一张内置测试页验证浏览器截图能力；返回 (ok, error_or_png)。"""
    log = logger or get_logger("bilinotify.screenshot")
    tmp = tempfile.mkdtemp(prefix="bln_browser_test_", dir=temp_dir())
    try:
        html_path = os.path.join(tmp, "test.html")
        page = """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;background:#f3f6fb;}
.card{width:720px;min-height:560px;margin:0;background:white;padding:42px 44px;
font-family:"Microsoft YaHei","Segoe UI",sans-serif;color:#14243c;}
.dot{display:inline-block;width:14px;height:14px;border-radius:7px;background:#12b76a;margin-right:10px;}
h1{font-size:34px;margin:18px 0 8px;} p{font-size:19px;line-height:1.8;color:#4b5b73;}
.box{margin-top:26px;padding:20px;border-radius:16px;background:#eaf3ff;border:1px solid #c9ddff;}
.mono{font-family:Consolas,monospace;font-size:15px;color:#33507a;margin-top:14px;}
</style></head><body><div class="card">
<div><span class="dot"></span><b style="font-size:17px;color:#0f955d;">海月Fairy 渲染正常</b></div>
<h1>浏览器截图测试</h1>
<p>这张测试图片由当前选择的浏览器无头渲染生成。<br>只要能看见完整的中文文字和圆角卡片，就说明卡片截图可用。</p>
<div class="box"><b>Chrome · Edge · Firefox</b><div class="mono">%s · %s · %s</div></div>
</div></body></html>""" % (
            browser.get("name"), browser.get("version") or "", time.strftime("%Y-%m-%d %H:%M"))
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(page)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        browser_mod.run_browser_screenshot(
            browser["provider"], browser["path"], html_path, out_path,
            os.path.join(tmp, "profile"), width=720, height=620,
            timeout=timeout, logger=log)
        crop_whitespace(out_path)
        return True, out_path
    except Exception as e:
        return False, str(e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
