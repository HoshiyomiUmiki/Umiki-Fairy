"""Local diagnostics, transfer and recovery. Never include credentials in reports."""
import copy
import ctypes
import json
import os
import socket
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path
from . import transport, scheduler, browser, screenshot
from .models import normalize_config, validate_config
from .qq import QQClient

ENDPOINTS = {"B站": "https://api.live.bilibili.com/", "QQ": "https://api.bot.qq.com/"}


def probe(url, timeout=4):
    """Public HTTPS HEAD only. An HTTP error still proves TLS connectivity."""
    request = urllib.request.Request(url, method="HEAD")
    try:
        try:
            response = transport.open_other(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            if response.code == 407:
                return "代理需要认证", None
            delta = None
            try:
                delta = round(parsedate_to_datetime(response.headers["Date"]).timestamp() - time.time())
            except (TypeError, ValueError, OverflowError, KeyError, AttributeError):
                pass
            return "可连接 (HTTP %s)" % response.code, delta
    except OSError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.gaierror):
            return "DNS 解析失败", None
        if isinstance(reason, ssl.SSLError):
            return "TLS 验证失败，请核对系统时间和证书", None
        if not transport.direct and urllib.request.getproxies().get("https"):
            return "连接失败，请检查系统代理", None
        return "连接失败或超时", None


def network_report():
    result = {}
    offsets = []
    for label, url in ENDPOINTS.items():
        status, delta = probe(url)
        result[label + " HTTPS"] = status
        if delta is not None:
            offsets.append(delta)
    result["时钟"] = ("无法获取服务器时间" if not offsets else
                      "偏差超过 2 分钟，请同步 Windows 时间" if max(map(abs, offsets)) > 120 else "正常")
    return result


def missing_keys(store):
    missing = []
    for bot in store.config["bots"]:
        try:
            if store.bot_secret(bot):
                continue
        except Exception:
            pass
        missing.append(bot)
    return missing


def verify_key(bot, secret):
    if not secret.strip():
        raise ValueError("密钥不能为空")
    return QQClient(bot["id"], bot["appid"], secret.strip()).verify()


def replace_key(store, bot, secret):
    with store._lock:
        current = next((b for b in store.config["bots"] if b["id"] == bot["id"]), None)
        if not current or current["appid"] != bot["appid"]:
            raise ValueError("机器人已变更，请重新选择")
        before = current.get("secret_dpapi", "")
        store.set_bot_secret(current, secret.strip())
        try:
            store.save_config()
        except Exception:
            current["secret_dpapi"] = before
            raise


def transfer_data(config):
    # 只迁移明确允许的字段，避免未知扩展字段带出凭据。
    from .models import default_config
    data = default_config()
    data["onboarding_done"] = True
    for key in data["settings"]:
        if key in config["settings"]:
            data["settings"][key] = copy.deepcopy(config["settings"][key])
    fields = {"bots":"id name owner_qq appid enabled bot_id username avatar share_url",
              "groups":"id name bot_id enabled openid",
              "rooms":"id name room_id up_name uid dynamic_uid bot_id enabled all_groups group_ids enable_close enable_live enable_dynamics enable_videos at_all"}
    for key, names in fields.items():
        data[key] = [{k:copy.deepcopy(row[k]) for k in names.split() if k in row}
                     for row in config[key]]
    for bot in data["bots"]:
        bot["secret_dpapi"] = ""
        for name in ("secret", "appsecret", "token", "_secret", "access_token"):
            bot.pop(name, None)
    settings = data["settings"]
    settings["dynamics"]["bili_cookie"] = ""
    settings["dynamics"].pop("_cookie_locked", None)
    settings["browser"] = {"provider": "", "path": ""}
    settings["autostart"] = False
    return {"format":"BiliLiveNotify/1", "config":data}


def load_transfer(path):
    if path.suffix.lower() != ".blnbackup" or path.stat().st_size > 8*1024**2:
        raise ValueError("请选择不超过 8 MB 的 .blnbackup 文件")
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if obj.get("format") != "BiliLiveNotify/1":
        raise ValueError("不支持的迁移文件")
    cfg = transfer_data(normalize_config(obj["config"]))["config"]
    check = copy.deepcopy(cfg)
    for bot in check["bots"]:
        bot["secret_dpapi"] = "pending"
    problems = validate_config(check)
    if problems:
        raise ValueError("；".join(problems[:2]))
    return cfg


def import_transfer(store, cfg):
    # 保留一组完整原文件，导入时不沿用旧群的待发送任务。
    from .models import default_state
    import uuid
    with store._lock:
        tag = uuid.uuid4().hex[:10]
        previous = store.config, store.state
        for path in (store.config_path, store.state_path):
            if path.exists():
                with path.with_name(path.name + ".before-" + tag).open("xb") as out:
                    out.write(path.read_bytes())
        try:
            store.config = cfg
            store.state = default_state()
            store.save_state()
            store.save_config()
        except Exception:
            store.config, store.state = previous
            store.save_state()
            raise


def screenshot_check(settings):
    first = browser.resolve_browser(settings.get("browser", {}))
    for item in screenshot.candidates(first):
        with tempfile.TemporaryDirectory(dir=screenshot.temp_dir()) as folder:
            ok, _ = screenshot.test_browser_screenshot(item, str(Path(folder)/"preview.png"), timeout=15)
            screenshot.remember(item, ok)
            if ok:
                return item["name"] + " 截图正常"
    return "不可用，将降级为普通图文或文字"


def online():
    try:
        flags = ctypes.c_ulong()
        return bool(ctypes.windll.wininet.InternetGetConnectedState(ctypes.byref(flags), 0))
    except Exception:
        return True


def recoverable(engine, check_all=False):
    if check_all or transport.failed or not online():
        # 检查仅使用公开域名，不发送 Cookie、密钥或消息。
        return any(probe(url, 3)[0].startswith("可连接") for url in ENDPOINTS.values())
    return True


def enable_crash_log(folder):
    import faulthandler
    import threading
    import logging
    global _crash
    try:
        path = folder/"crash.log"
        if path.is_file() and path.stat().st_size > 1024**2:
            path.replace(folder/"crash.log.old")
        _crash = path.open("ab")
        faulthandler.enable(file=_crash, all_threads=True)
    except (OSError, RuntimeError):
        pass
    def hook(args):
        logging.getLogger("bilinotify").error("后台线程异常 %s", args.thread.name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    threading.excepthook = hook


def local_checks(store):
    import shutil
    cfg = store.config_copy()
    root = store.data_dir
    free = shutil.disk_usage(root).free // 1024**2
    result = {"程序目录": f"可写，剩余 {free} MB" if free >= 100 else f"空间偏低，仅 {free} MB",
              "配置": store.load_error or "已读取",
              "机器人密钥": f"{len(missing_keys(store))} 个需要恢复" if missing_keys(store) else "无失效密钥",
              "网络方式": "直连" if transport.direct else "系统代理设置"}
    if scheduler.is_autostart_enabled():
        result["开机启动"] = "当前副本已注册"
    elif cfg["settings"].get("autostart"):
        result["开机启动"] = "路径可能已移动，请在设置中重新开启"
    else:
        result["开机启动"] = "未开启"
    result["无效自启项"] = str(len(scheduler.stale_entries())) + " 个"
    item = browser.resolve_browser(cfg["settings"].get("browser"))
    result["截图浏览器"] = item["name"] if item else "未找到，使用普通消息"
    if screenshot.last_browser:
        result["上次截图"] = screenshot.last_browser
    result["运行组件"] = "Python、Qt、SSL 已加载"
    if (root / "crash.log").exists() and (root / "crash.log").stat().st_size:
        result["异常记录"] = "发现 crash.log，可在本机检查"
    return result


def track_extraction(folder):
    """匹配本副本记录与临时目录内的随机标记，仅回收超过一天的异常退出残留。"""
    import re
    import uuid
    import shutil
    import atexit
    if not getattr(sys, "frozen", False):
        return
    root = Path(tempfile.gettempdir()).resolve()
    current = Path(sys._MEIPASS).resolve()
    if current.parent != root or not re.fullmatch(r"_MEI[a-zA-Z0-9]+", current.name):
        return
    records = folder / "tmp" / "extractions"
    if records.is_symlink() or records.is_junction() or records.parent.is_symlink() or records.parent.is_junction():
        return
    records.mkdir(parents=True, exist_ok=True)
    for record in records.glob("*.run"):
        try:
            if record.is_symlink() or time.time() - record.stat().st_mtime < 86400:
                continue
            name, pid, token = record.read_text(encoding="ascii").split()
            if not re.fullmatch(r"_MEI[a-zA-Z0-9]+", name) or not re.fullmatch("[0-9a-f]{32}",token):
                continue
            target = root / name
            if not target.exists():
                record.unlink()
                continue
            if target == current or target.resolve().parent != root or target.is_symlink() or target.is_junction():
                continue
            marker = target / ".bln-owner"
            if marker.is_symlink() or marker.read_text(encoding="ascii") != token:
                continue
            kernel = ctypes.WinDLL("kernel32",use_last_error=True)
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = kernel.OpenProcess(0x1000, False, int(pid))
            if handle:
                kernel.CloseHandle(ctypes.c_void_p(handle))
                continue
            if ctypes.get_last_error() != 87:
                continue
            if not (target / "assets" / "app.ico").is_file() or not (target / "PySide6").is_dir():
                continue
            shutil.rmtree(target)
            record.unlink()
        except (OSError, ValueError):
            continue
    token = uuid.uuid4().hex
    record = records / (token + ".run")
    (current / ".bln-owner").write_text(token, encoding="ascii")
    record.write_text(f"{current.name} {os.getpid()} {token}", encoding="ascii")
    atexit.register(record.unlink, missing_ok=True)
