# -*- coding: utf-8 -*-
"""配置与状态的原子读写、DPAPI 密钥保护。"""
import copy
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import dpapi
from .models import (default_config, default_state, new_id, normalize_config,
                     normalize_state)
from .paths import app_data_dir
from .models import validate_config


class DamagedFile(ValueError):
    def __init__(self, path, reason):
        self.path = path
        super().__init__(f"无法加载 {path.name}，原文件已保留。\n{reason}")


class Store:
    def __init__(self, data_dir=None):
        self.data_dir = Path(data_dir) if data_dir else app_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.data_dir / "config.json"
        self.state_path = self.data_dir / "state.json"
        self.load_error = ""
        self._lock = threading.RLock()
        self.config = self._load_config()
        self.state = self._load_state()
        self._last_state = None

    # ---------- 读 ----------
    @staticmethod
    def _read_checked(path, config):
        try:
            if path.is_symlink():
                raise ValueError("不允许符号链接")
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("需要 JSON 对象")
            if config:
                for key in ("rooms", "groups", "bots"):
                    if not isinstance(raw.get(key, []), list):
                        raise ValueError(f"{key} 字段应为列表")
                    for row in raw.get(key, []):
                        if not isinstance(row, dict) or not isinstance(row.get("enabled", True), bool):
                            raise ValueError(f"{key} 项格式错误")
                if not isinstance(raw.get("settings", {}), dict):
                    raise ValueError("设置格式错误")
                cfg = normalize_config(raw)
                dyn = cfg["settings"]["dynamics"]
                try:
                    dyn["bili_cookie"] = dpapi.unprotect(dyn.get("bili_cookie") or "")
                except dpapi.DPAPIError:
                    dyn["bili_cookie"] = ""
                    dyn["_cookie_locked"] = True
                if not isinstance(cfg["settings"].get("notify_close"), bool):
                    raise ValueError("下播默认值无效")
                for r in cfg["rooms"]:
                    if r.get("enable_close") is not None and not isinstance(r["enable_close"], bool):
                        raise ValueError("下播设置无效")
                # 允许用户在编辑器中修复尚未完成的绑定。
                for key in ("poll_interval", "dynamic_poll_interval"):
                    value = int(cfg["settings"][key])
                    if not (5 if key == "poll_interval" else 30) <= value <= 3600:
                        raise ValueError("轮询间隔无效")
                for room in cfg["rooms"]:
                    if not all(isinstance(room.get(flag, True), bool) for flag in
                               ("enable_live", "enable_dynamics", "enable_videos", "all_groups")):
                        raise ValueError("直播间开关必须是布尔值")
                for key in ("rooms", "bots", "groups"):
                    ids = [r.get("id") for r in cfg[key]]
                    if len(set(ids)) != len(ids) or not all(ids):
                        raise ValueError(f"{key} 中有空白或重复标识")
                for room in cfg["rooms"]:
                    int(room.get("dynamic_uid") or 0)
                return cfg
            if not isinstance(raw.get("rooms", {}), dict) or not isinstance(raw.get("at_all_usage", {}), dict):
                raise ValueError("运行状态格式错误")
            for rs in raw.get("rooms", {}).values():
                if not isinstance(rs, dict) or not isinstance(rs.get("dynamics", {}), dict):
                    raise ValueError("直播间状态格式错误")
                int(rs.get("dynamics", {}).get("last_pub_ts") or 0)
                if rs.get("live_status") not in (None, 0, 1) or not isinstance(rs.get("pending", []), list):
                    raise ValueError("直播或补发状态错误")
                for task in rs.get("pending", []):
                    if not isinstance(task, dict):
                        raise ValueError("补发记录格式错误")
                    int(task.get("attempts", 0))
                    time.localtime(float(task.get("expires", 0)))
                    task.setdefault("_pid", new_id("retry"))
            raw["history"] = [row for row in raw.get("history", [])
                              if isinstance(row, list) and len(row) == 5][-200:]
            return normalize_state(raw)
        except FileNotFoundError:
            raise
        except Exception as exc:
            raise DamagedFile(path, exc) from exc

    @staticmethod
    def backups(path):
        return [path.with_name(path.name + suffix) for suffix in (".bak", ".bak.2", ".bak.3")]

    @classmethod
    def restore(cls, path, backup):
        if backup not in cls.backups(path) or path.is_symlink():
            raise ValueError("备份路径无效")
        cls._read_checked(backup, path.name == "config.json")
        if path.exists():
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".broken-", delete=False) as out:
                out.write(path.read_bytes())
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            out.write(backup.read_bytes())
        os.replace(out.name, path)

    def _load_config(self):
        try:
            cfg = self._read_checked(self.config_path, True)
            self.load_error = "；".join(validate_config(cfg)[:2])
            return cfg
        except FileNotFoundError:
            return default_config()

    def _load_state(self):
        try:
            return self._read_checked(self.state_path, False)
        except FileNotFoundError:
            return default_state()

    def reload_config(self):
        with self._lock:
            self.config = self._load_config()
        return self.config

    def reload_state(self):
        with self._lock:
            self.state = self._load_state()
        return self.state

    def state_copy(self, include_history=True):
        with self._lock:
            if include_history:
                return copy.deepcopy(self.state)
            return copy.deepcopy({k:v for k,v in self.state.items() if k != "history"})

    def config_copy(self):
        with self._lock:
            return copy.deepcopy(self.config)

    # ---------- 写 ----------
    def _write_json(self, path, obj):
        path = Path(path)
        if path == self.config_path:
            obj = copy.deepcopy(obj)
            dyn = obj["settings"]["dynamics"]
            dyn.pop("_cookie_locked", None)
            dyn["bili_cookie"] = dpapi.protect(dyn.get("bili_cookie") or "")
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", newline="\n",
                                             dir=path.parent, prefix=path.name+".", suffix=".tmp",
                                             delete=False) as f:
                tmp = Path(f.name)
                json.dump(obj, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            if path.exists():
                try:
                    backups = self.backups(path)
                    if path == self.config_path:
                        for i in (2, 1):
                            if backups[i-1].is_file():
                                os.replace(backups[i-1], backups[i])
                    if path == self.config_path:
                        old = json.loads(path.read_text(encoding="utf-8-sig"))
                        previous = old.get("settings", {}).get("dynamics", {})
                        raw = previous.get("bili_cookie") or ""
                        if raw and not raw.startswith("dpapi:"):
                            previous["bili_cookie"] = dpapi.protect(raw)
                            backups[0].write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf8")
                        else:
                            shutil.copy2(path, backups[0])
                    else:
                        shutil.copy2(path, backups[0])
                except OSError as exc:
                    raise OSError(f"无法备份 {path.name}，已保留原文件。") from exc
            for attempt in range(3):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise PermissionError(f"{path.name} 被占用或无写入权限，原文件已保留。")
                    time.sleep(0.08)
        finally:
            try:
                if tmp and tmp.exists():
                    tmp.unlink()
            except Exception:
                pass

    def save_config(self):
        with self._lock:
            self._write_json(self.config_path, self.config)

    def save_state(self):
        with self._lock:
            if self._last_state == self.state and self.state_path.exists():
                return
            self._write_json(self.state_path, self.state)
            self._last_state = copy.deepcopy(self.state)

    def save_all(self):
        with self._lock:
            self._write_json(self.config_path, self.config)
            self.save_state()

    # ---------- 密钥 ----------
    def set_bot_secret(self, bot, secret):
        """把明文 AppSecret 用 DPAPI 加密后写入 bot['secret_dpapi']。"""
        if not secret:
            raise ValueError("AppSecret 不能为空")
        bot["secret_dpapi"] = dpapi.protect(secret)

    def bot_secret(self, bot):
        return dpapi.unprotect(bot.get("secret_dpapi") or "")

    def make_bot(self, name, owner_qq, appid, secret):
        bot = {
            "id": new_id("bot"),
            "name": (name or "QQ 机器人").strip(),
            "owner_qq": str(owner_qq or "").strip(),
            "appid": str(appid or "").strip(),
            "secret_dpapi": "",
            "enabled": True,
            "bot_id": "",
            "username": "",
            "avatar": "",
            "share_url": "",
        }
        self.set_bot_secret(bot, secret)
        return bot

    # ---------- 删除辅助：调用方负责先处理引用 ----------
    def remove_bot(self, bot_id):
        with self._lock:
            self.config["bots"] = [b for b in self.config["bots"] if b.get("id") != bot_id]
            self.config["groups"] = [g for g in self.config["groups"] if g.get("bot_id") != bot_id]
            for r in self.config["rooms"]:
                if r.get("bot_id") == bot_id:
                    r["enabled"] = False
            self.save_config()

    def remove_group(self, group_id):
        with self._lock:
            self.config["groups"] = [g for g in self.config["groups"] if g.get("id") != group_id]
            for r in self.config["rooms"]:
                r["group_ids"] = [g for g in r.get("group_ids", []) if g != group_id]
            self.save_config()

    def remove_room(self, room_id):
        with self._lock:
            self.config["rooms"] = [r for r in self.config["rooms"] if r.get("id") != room_id]
            self.state.get("rooms", {}).pop(room_id, None)
            self.save_all()
