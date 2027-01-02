# -*- coding: utf-8 -*-
"""添加 / 编辑对话框：机器人、直播间、绑定个人或群、发送测试。"""
import os
import time

from PySide6.QtCore import Qt, QTimer, Signal, QObject, QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                               QScrollArea, QTableWidget, QTableWidgetItem,
                               QHeaderView, QTextEdit, QVBoxLayout, QWidget)

from ..core import bilibili
from ..core.capture import GroupCapture
from ..core.logutil import get_logger
from ..core.models import (bot_by_id, new_id, room_by_id, room_state, target_groups,
                           validate_config)
from ..core.qq import QQClient, friendly_hint
from . import widgets
from .workers import run_async

logger = get_logger("bilinotify.ui")


def error_text(exc):
    try:
        return friendly_hint(exc)
    except Exception:
        return str(exc) or exc.__class__.__name__


def _field_label(text):
    lb = QLabel(text)
    lb.setStyleSheet("color:#3B4A61; font-size:12px;")
    return lb


# ====================================================================== 机器人
class BotDialog(QDialog):
    """添加或编辑 QQ 官方机器人。主 QQ 号仅作备注，可多个不同主号的机器人并存。"""

    def __init__(self, store, parent=None, bot=None):
        super().__init__(parent)
        self.store = store
        self.bot = bot
        self.result_bot_id = bot.get("id") if bot else ""
        self.setWindowTitle("编辑机器人" if bot else "添加官方机器人")
        self.setMinimumWidth(540)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 22, 24, 20)
        v.setSpacing(10)
        v.addWidget(widgets.label("编辑 QQ 官方机器人" if bot else "添加 QQ 官方机器人",
                                  "pagetitle"))
        v.addWidget(widgets.label("在 QQ 开放平台（q.qq.com）创建机器人后，把 AppID 与 AppSecret 填入。"
                                  "每个机器人可对应不同的主 QQ 号；互不影响，可绑定多个。",
                                  "hint", wrap=True))
        f = QFormLayout()
        f.setSpacing(10)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.name_edit = QLineEdit((bot or {}).get("name") or "")
        self.name_edit.setPlaceholderText("例如：直播通知-A号")
        self.owner_edit = QLineEdit((bot or {}).get("owner_qq") or "")
        self.owner_edit.setPlaceholderText("仅作分辨备注，例如：123456789")
        self.appid_edit = QLineEdit((bot or {}).get("appid") or "")
        self.appid_edit.setPlaceholderText("QQ 开放平台 › 开发设置 › AppID（纯数字）")
        self.secret_edit = QLineEdit()
        self.secret_edit.setEchoMode(QLineEdit.Password)
        self.secret_edit.setPlaceholderText("留空表示不修改已保存的 AppSecret" if bot else "AppSecret")
        self.show_secret = QCheckBox("显示 AppSecret")
        f.addRow(_field_label("显示名称"), self.name_edit)
        f.addRow(_field_label("主 QQ 号（备注）"), self.owner_edit)
        f.addRow(_field_label("AppID"), self.appid_edit)
        f.addRow(_field_label("AppSecret"), self.secret_edit)
        f.addRow("", self.show_secret)
        v.addLayout(f)
        self.show_secret.toggled.connect(
            lambda on: self.secret_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        if bot:
            info = QLabel("机器人账号：%s　Bot ID：%s" % (
                bot.get("username") or "（尚未验证）", bot.get("bot_id") or "—"))
            info.setProperty("role", "hint")
            info.setWordWrap(True)
            v.addWidget(info)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#B42318;")
        v.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = widgets.button("取消")
        cancel.clicked.connect(self.reject)
        self.save_btn = widgets.button("验证并保存", "primary")
        self.save_btn.clicked.connect(self._on_save)
        row.addWidget(cancel)
        row.addWidget(self.save_btn)
        v.addLayout(row)

    def _on_save(self):
        name = self.name_edit.text().strip()
        owner = self.owner_edit.text().strip()
        appid = self.appid_edit.text().strip()
        secret = self.secret_edit.text().strip()
        if not name:
            return self._error("请填写显示名称。")
        if not appid.isdigit():
            return self._error("AppID 应为纯数字，请到 QQ 开放平台复制。")
        if owner and not owner.isdigit():
            return self._error("主 QQ 号只填数字（可留空，仅作备注）。")
        if not secret:
            if not self.bot:
                return self._error("请填写 AppSecret。")
            try:
                secret = self.store.bot_secret(self.bot)
            except Exception as e:
                return self._error("无法读取已保存的 AppSecret：%s。请重新填写。" % e)
        if not secret:
            return self._error("请填写 AppSecret。")
        self.status.setStyleSheet("color:#6C7A90;")
        self.status.setText("正在连接 QQ 开放平台验证 AppID 与 AppSecret，请稍候…")

        def work():
            c = QQClient("verify", appid, secret)
            return c.verify()

        run_async(work, lambda me: self._ok(me, name, owner, appid, secret),
                  self._fail, busy=self.save_btn)

    def _error(self, text):
        self.status.setStyleSheet("color:#B42318;")
        self.status.setText(text)

    def _fail(self, exc):
        self._error("验证失败：" + error_text(exc))

    def _ok(self, me, name, owner, appid, secret):
        me = me or {}
        try:
            if self.bot:
                bot = bot_by_id(self.store.config, self.bot["id"])
                if bot is None:
                    raise RuntimeError("机器人已不存在")
                bot["name"] = name
                bot["owner_qq"] = owner
                bot["appid"] = appid
                if self.secret_edit.text().strip():
                    self.store.set_bot_secret(bot, secret)
            else:
                bot = self.store.make_bot(name, owner, appid, secret)
                bot["enabled"] = True
                self.store.config["bots"].append(bot)
            bot["bot_id"] = str(me.get("id") or bot.get("bot_id") or "")
            bot["username"] = me.get("username") or bot.get("username") or ""
            bot["avatar"] = me.get("avatar") or bot.get("avatar") or ""
            bot["share_url"] = me.get("share_url") or bot.get("share_url") or ""
            # 验证成功但机器人资料可能缺少 share_url；保留旧值即可
            self.store.save_config()
            self.result_bot_id = bot["id"]
            logger.info("机器人已保存：%s（%s）", name, bot.get("username") or appid)
            self.accept()
        except Exception as e:
            self._error("保存失败：" + error_text(e))


# ====================================================================== 直播间
class RoomDialog(QDialog):
    """添加/编辑监听直播间：直播间号、负责机器人、接收对象与通知类型。"""

    def __init__(self, store, engine=None, parent=None, room=None, preset_bot_id=None):
        super().__init__(parent)
        self.store = store
        self.engine = engine
        self.room = room
        self.setWindowTitle("编辑直播间" if room else "添加直播间")
        self.setMinimumSize(640, 640)
        self.resize(660, 760)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(widgets.label("编辑监听直播间" if room else "添加 B 站直播间", "pagetitle"))
        head.addStretch(1)
        outer.addLayout(head)
        outer.addWidget(widgets.label("输入直播间号或直播间链接。一个机器人可以负责多个直播间，"
                                      "一个直播间也可以选自己的负责机器人。", "hint", wrap=True))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(2, 2, 8, 8)
        v.setSpacing(12)

        # 基本信息卡片
        c = widgets.card()
        cv = QVBoxLayout(c)
        cv.setContentsMargins(16, 14, 16, 14)
        cv.setSpacing(10)
        cv.addWidget(widgets.label("直播间", "sectiontitle"))
        row = QHBoxLayout()
        self.room_edit = QLineEdit()
        self.room_edit.setPlaceholderText("直播间号，如 12345，或粘贴直播间链接")
        if room:
            self.room_edit.setText(str(room.get("room_id") or ""))
        self.query_btn = widgets.button("查询直播间")
        self.query_btn.clicked.connect(self._on_query)
        row.addWidget(self.room_edit, 1)
        row.addWidget(self.query_btn)
        cv.addLayout(row)
        self.info_label = QLabel("输入直播间号后点击「查询直播间」，会自动获取 UP 主昵称与 UID，防止填错。")
        self.info_label.setWordWrap(True)
        self.info_label.setProperty("role", "hint")
        cv.addWidget(self.info_label)
        f = QFormLayout()
        f.setSpacing(8)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.up_edit = QLineEdit((room or {}).get("up_name") or "")
        self.up_edit.setPlaceholderText("UP 主昵称（可留空自动获取）")
        # B 站 UID 可能大于 32 位整数的上限，不能用 QSpinBox（C++ int）。
        self.dyn_uid = QLineEdit()
        self.dyn_uid.setValidator(QRegularExpressionValidator(
            QRegularExpression(r"[0-9]{0,24}"), self.dyn_uid))
        self.dyn_uid.setText(str(int((room or {}).get("dynamic_uid")
                                     or (room or {}).get("uid") or 0)))
        self.dyn_uid.setPlaceholderText("查询直播间后自动填入")
        self.dyn_uid.setToolTip("用于抓取 B 站空间动态的 UID。查询直播间后会自动填入；不改 UID 可保持动态监控。")
        f.addRow(_field_label("UP 主昵称"), self.up_edit)
        f.addRow(_field_label("B 站 UID（动态）"), self.dyn_uid)
        cv.addLayout(f)
        v.addWidget(c)

        # 发送设置卡片
        c2 = widgets.card()
        c2v = QVBoxLayout(c2)
        c2v.setContentsMargins(16, 14, 16, 14)
        c2v.setSpacing(9)
        c2v.addWidget(widgets.label("发送设置", "sectiontitle"))
        f2 = QFormLayout()
        f2.setSpacing(8)
        f2.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.bot_combo = QComboBox()
        self.bot_combo.setMinimumWidth(300)
        for b in store.config.get("bots", []):
            title = b.get("name") or "未命名机器人"
            if not b.get("enabled", True):
                title += "（已停用）"
            if b.get("username"):
                title += " · " + b["username"]
            self.bot_combo.addItem(title, b.get("id"))
        f2.addRow(_field_label("负责发送的机器人"), self.bot_combo)
        self.bot_hint = QLabel("")
        self.bot_hint.setProperty("role", "hint")
        self.bot_hint.setWordWrap(True)
        f2.addRow("", self.bot_hint)
        self.all_groups = QCheckBox("全部已启用群（不含个人，取消后可混选）")
        self.all_groups.setChecked(bool((room or {}).get("all_groups", not any(g.get("openid","").startswith("c2c:") for g in self.store.config["groups"]))))
        self.all_groups.setToolTip("取消勾选后，可在下方专门挑选接收对象。")
        f2.addRow(_field_label("接收对象"), self.all_groups)
        c2v.addLayout(f2)
        self.group_list = QListWidget()
        self.group_list.setMaximumHeight(130)
        self.group_list.setVisible(not self.all_groups.isChecked())
        self.all_groups.toggled.connect(lambda on: self.group_list.setVisible(not on))
        c2v.addWidget(self.group_list)
        self.group_hint = QLabel("")
        self.group_hint.setProperty("role", "hint")
        self.group_hint.setWordWrap(True)
        c2v.addWidget(self.group_hint)
        self.enabled_cb = QCheckBox("启用这个直播间")
        self.enabled_cb.setChecked(bool((room or {}).get("enabled", True)))
        self.live_cb = QCheckBox("开播通知")
        self.live_cb.setChecked(bool((room or {}).get("enable_live", True)))
        self.dyn_cb = QCheckBox("B 站动态通知（不含投稿视频）")
        self.dyn_cb.setChecked(bool((room or {}).get("enable_dynamics", True)))
        self.video_cb = QCheckBox("B 站新视频提醒（从投稿动态中单独拆出）")
        self.video_cb.setToolTip("B 站每投递一个视频都会同时生成一条动态（DYNAMIC_TYPE_AV）。"
                                 "启用后会按「新视频模板」单独提醒；关闭则跳过这类动态。")
        self.video_cb.setChecked(bool((room or {}).get(
            "enable_videos", (room or {}).get("enable_dynamics", True))))
        c2v.addWidget(self.enabled_cb)
        c2v.addWidget(self.live_cb)
        self.close_combo = QComboBox()
        self.close_combo.addItems(["下播通知 · 跟随全局", "下播通知 · 开启", "下播通知 · 关闭"])
        self.close_combo.setCurrentIndex([None, True, False].index((room or {}).get("enable_close")))
        c2v.addWidget(self.close_combo)
        c2v.addWidget(self.dyn_cb)
        c2v.addWidget(self.video_cb)

        c2v.addWidget(widgets.hline())
        c2v.addWidget(widgets.label("提醒时 @全体（覆盖全局设置）", "sectiontitle"))
        at_all = (room or {}).get("at_all") or {}
        f3 = QFormLayout()
        f3.setSpacing(8)
        f3.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.at_open_combo = QComboBox()
        self.at_dyn_combo = QComboBox()
        self.at_video_combo = QComboBox()
        at_combos = (("开播提醒", self.at_open_combo, "open"),
                     ("动态提醒", self.at_dyn_combo, "dynamic"),
                     ("新视频提醒", self.at_video_combo, "video"))
        for caption, combo, key in at_combos:
            combo.addItem("跟随全局设置", None)
            combo.addItem("开启 @全体", True)
            combo.addItem("关闭 @全体", False)
            val = at_all.get(key, None)
            combo.setCurrentIndex(0 if val is None else (1 if val else 2))
            f3.addRow(_field_label(caption), combo)
        c2v.addLayout(f3)
        c2v.addWidget(widgets.label(
            "QQ 官方要求机器人是群管理员，且同一群每日只能 @全体 一次；额度在发送前占用，"
            "发送失败会自动降级为普通提醒。", "hint", wrap=True))
        v.addWidget(c2)

        if room and engine is not None:
            c3 = widgets.card()
            c3v = QVBoxLayout(c3)
            c3v.setContentsMargins(16, 12, 16, 12)
            c3v.addWidget(widgets.label("动态基线", "sectiontitle"))
            c3v.addWidget(widgets.label("把当前最新动态设为基线，不会补发历史动态。刚添加/修改 UID 时建议执行。",
                                         "hint", wrap=True))
            self.baseline_btn = widgets.button("重建动态基线")
            self.baseline_btn.clicked.connect(self._on_baseline)
            c3v.addWidget(self.baseline_btn, 0, Qt.AlignLeft)
            v.addWidget(c3)
        v.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#B42318;")
        outer.addWidget(self.status)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        cancel = widgets.button("取消")
        cancel.clicked.connect(self.reject)
        self.save_btn = widgets.button("保存直播间", "primary")
        self.save_btn.clicked.connect(self._on_save)
        bottom.addWidget(cancel)
        bottom.addWidget(self.save_btn)
        outer.addLayout(bottom)

        # 初始选择机器人
        if self.bot_combo.count() == 0:
            self.bot_combo.addItem("（请先在「机器人」页添加）", None)
            self.save_btn.setEnabled(False)
        else:
            want = (room or {}).get("bot_id") or preset_bot_id
            idx = self.bot_combo.findData(want)
            self.bot_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.bot_combo.currentIndexChanged.connect(self._rebuild_groups)
        self._rebuild_groups()

    def _current_bot_id(self):
        return self.bot_combo.currentData()

    def _rebuild_groups(self, *_):
        bid = self._current_bot_id()
        old_checked = set()
        for i in range(self.group_list.count()):
            it = self.group_list.item(i)
            if it.checkState() == Qt.Checked:
                old_checked.add(it.data(Qt.UserRole))
        room_groups = set((self.room or {}).get("group_ids") or [])
        self.group_list.clear()
        n = 0
        for g in self.store.config.get("groups", []):
            if g.get("bot_id") != bid:
                continue
            n += 1
            it = QListWidgetItem("%s  ·  %s…%s" % (
                g.get("name") or "QQ 群", (g.get("openid") or "")[:12], (g.get("openid") or "")[-5:]))
            it.setData(Qt.UserRole, g.get("id"))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            if room_groups:
                checked = g.get("id") in room_groups
            else:
                checked = not g.get("openid", "").startswith("c2c:") and (
                    self.all_groups.isChecked() or bool((self.room or {}).get("all_groups")))
            it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.group_list.addItem(it)
        if n:
            self.group_hint.setText("该机器人已绑定 %d 个接收对象；取消「全部群」时可在这里专门勾选。" % n)
        else:
            self.group_hint.setText("该机器人还没有绑定接收对象，请先到「接收对象」页捕获。")
        self.bot_hint.setText("该机器人将负责发送这个直播间的通知。" if bid else "")

    def _on_query(self):
        rid = bilibili.parse_room_input(self.room_edit.text())
        if not rid:
            self._error("请输入正确的直播间号或直播间链接。")
            return
        self.room_edit.setText(str(rid))
        self.status.setStyleSheet("color:#6C7A90;")
        self.status.setText("正在查询 B 站直播间信息…")

        def work():
            return bilibili.fetch_room_info(rid)

        run_async(work, self._query_ok, self._fail, busy=self.query_btn)

    def _query_ok(self, info):
        self.room_edit.setText(str(info.get("room_id") or self.room_edit.text()))
        self.up_edit.setText(info.get("up_name") or "")
        self.dyn_uid.setText(str(int(info.get("uid") or 0)))
        st_text, _ = widgets.fmt_state(info.get("live_status"))
        self.info_label.setText("直播间 %s　UP 主：%s（UID %s）　当前：%s\n标题：%s" % (
            info.get("room_id"), info.get("up_name") or "未知", info.get("uid"),
            st_text, info.get("title") or "—"))
        self.status.setStyleSheet("color:#0B7A46;")
        self.status.setText("已获取直播间信息，请确认无误后保存。")

    def _fail(self, exc):
        self._error("操作失败：" + error_text(exc))

    def _error(self, text):
        self.status.setStyleSheet("color:#B42318;")
        self.status.setText(text)

    def _on_save(self):
        rid = bilibili.parse_room_input(self.room_edit.text())
        if not rid:
            return self._error("请输入正确的直播间号或直播间链接。")
        bid = self._current_bot_id()
        if not bid:
            return self._error("请先添加并选择一个 QQ 官方机器人。")
        for r in self.store.config.get("rooms", []):
            if self.room and r.get("id") == self.room.get("id"):
                continue
            if int(r.get("room_id") or 0) == rid:
                return self._error("直播间 %s 已在监听列表中，请直接编辑已有的直播间。" % rid)
        custom_ids = []
        if not self.all_groups.isChecked():
            for i in range(self.group_list.count()):
                it = self.group_list.item(i)
                if it.checkState() == Qt.Checked:
                    custom_ids.append(it.data(Qt.UserRole))
            if not custom_ids:
                return self._error("已取消「全部群」，请至少勾选一个接收对象；或重新勾上「全部群」。")
        uid_text = self.dyn_uid.text().strip()
        try:
            uid = int(uid_text) if uid_text else 0
        except ValueError:
            return self._error("UID 格式不正确：请输入纯数字。")
        if uid < 0:
            return self._error("UID 格式不正确：请输入纯数字。")
        if (self.dyn_cb.isChecked() or self.video_cb.isChecked()) and uid <= 0:
            return self._error("开启了动态或新视频通知，但 UID 为 0。请先点击「查询直播间」自动填入 B 站 UID。")
        old = self.room or {}
        rid_internal = old.get("id") or new_id("room")
        try:
            data = {
                "id": rid_internal,
                "room_id": rid,
                "uid": int(old.get("uid") or uid),
                "dynamic_uid": uid,
                "up_name": self.up_edit.text().strip(),
                "bot_id": bid,
                "all_groups": self.all_groups.isChecked(),
                "group_ids": custom_ids,
                "enabled": self.enabled_cb.isChecked(),
                "enable_live": self.live_cb.isChecked(),
                "enable_close": [None, True, False][self.close_combo.currentIndex()],
                "enable_dynamics": self.dyn_cb.isChecked(),
                "enable_videos": self.video_cb.isChecked(),
                "at_all": {"open": self.at_open_combo.currentData(),
                           "dynamic": self.at_dyn_combo.currentData(),
                           "video": self.at_video_combo.currentData()},
            }
            if self.room:
                # 只更新 UI 负责的字段
                old_identity = (old.get("room_id"), old.get("uid"), old.get("dynamic_uid"))
                self.room.update(data)
                new_identity = (data["room_id"], data["uid"], data["dynamic_uid"])
                if old_identity != new_identity:
                    st = room_state(self.store.state, rid_internal)
                    st["dynamics"] = {"last_pub_ts": 0, "last_id": "", "initialized": False}
                    st["live_status"] = None
                    st["started_at"] = ""
                    st["last_title"] = ""
                    st["last_notify_ts"] = 0
                    st["last_notify_kind"] = ""
                self.store.save_all()
                self.result_room_id = self.room["id"]
            else:
                self.store.config["rooms"].append(data)
                room_state(self.store.state, rid_internal)
                self.store.save_all()
                self.result_room_id = rid_internal
            logger.info("直播间已保存：%s（UP：%s）", rid, data["up_name"])
            self.accept()
        except Exception as e:
            self._error("保存失败：" + error_text(e))

    def _on_baseline(self):
        if not (self.room and self.engine):
            return
        self.baseline_btn.setEnabled(False)
        self.status.setStyleSheet("color:#6C7A90;")
        self.status.setText("正在重建动态基线（可能需要几秒，网络不稳时会自动重试）…")

        def work():
            return self.engine.rebuild_baseline(self.room["id"], attempts=3, wait_seconds=5)

        run_async(work, self._baseline_ok, self._baseline_fail, busy=self.baseline_btn)

    def _baseline_ok(self, latest):
        self.status.setStyleSheet("color:#0B7A46;")
        did = latest.get("id") if isinstance(latest, dict) else latest
        self.status.setText("动态基线已重建，最新动态 ID：%s。不会补发历史动态。" % did)
        widgets.info(self, "完成", "动态基线已更新到最新动态（%s）。" % did)

    def _baseline_fail(self, exc):
        self._error("重建动态基线失败：" + error_text(exc))


# ====================================================================== 群捕获
class _CaptureBridge(QObject):
    group = Signal(dict)
    status = Signal(str)


class GroupCaptureDialog(QDialog):
    """启动 QQ 官方网关，通过 @机器人 捕获群 openid。"""

    def __init__(self, store, bot_id, parent=None):
        super().__init__(parent)
        self.store = store
        self.bot_id = bot_id
        self.capture = None
        self.selected_openids = []
        self._rows = {}
        self.setWindowTitle("绑定个人或群")
        self.setMinimumSize(720, 540)
        bot = bot_by_id(store.config, bot_id)
        if not bot:
            raise RuntimeError("机器人不存在")
        try:
            self._secret = store.bot_secret(bot)
        except Exception as e:
            self._secret = ""
            logger.warning("读取机器人密钥失败：%s", e)
        self.bot = bot
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 18)
        v.setSpacing(8)
        v.addWidget(widgets.label("绑定个人或群", "pagetitle"))
        v.addWidget(widgets.label("机器人：%s（%s）" % (
            bot.get("name") or bot.get("username") or "QQ 机器人", bot.get("appid") or ""),
            "pagesub", wrap=True))
        steps = QLabel(
            "等待连接后，让个人接收者私聊机器人发送约定文字，或在群里 @机器人。\n"
            "核对消息内容并勾选目标。个人标识以 c2c: 开头。绑定后请另行测试主动推送，权限由 QQ 决定。")
        steps.setWordWrap(True)
        steps.setStyleSheet("color:#42526B; background:#FFFFFF; border:1px solid #E4E8F0;"
                            "border-radius:10px; padding:12px 14px; line-height:150%;")
        v.addWidget(steps)
        row = QHBoxLayout()
        self.dot = QLabel("●")
        self.dot.setStyleSheet("color:#94A3B8; font-size:15px;")
        self.status = QLabel("准备启动 QQ 网关监听…")
        self.status.setWordWrap(True)
        self.status.setProperty("role", "hint")
        row.addWidget(self.dot)
        row.addWidget(self.status, 1)
        v.addLayout(row)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["选择", "接收标识", "最近事件 / 内容", "时间"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        v.addWidget(self.table, 1)
        manual = QHBoxLayout()
        self.manual_edit = QLineEdit()
        self.manual_edit.setPlaceholderText("也可以手动填写 group_openid（32 位字母数字）")
        manual_btn = widgets.button("添加手动 openid")
        manual_btn.clicked.connect(self._on_manual)
        manual.addWidget(self.manual_edit, 1)
        manual.addWidget(manual_btn)
        v.addLayout(manual)
        self.count_label = widgets.label("", "hint")
        v.addWidget(self.count_label)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        cancel = widgets.button("取消")
        cancel.clicked.connect(self.reject)
        self.add_btn = widgets.button("绑定所选对象", "primary")
        self.add_btn.setEnabled(False)
        self.add_btn.clicked.connect(self._accept_selected)
        bottom.addWidget(cancel)
        bottom.addWidget(self.add_btn)
        v.addLayout(bottom)
        self._bridge = _CaptureBridge(self)
        self._bridge.group.connect(self._on_group)
        self._bridge.status.connect(self._on_status)
        QTimer.singleShot(200, self._start_capture)

    def _start_capture(self):
        if self.capture is not None:
            return
        if not self._secret or not self.bot.get("appid"):
            self._on_status("该机器人缺少 AppID 或 AppSecret，请先在「机器人」页编辑并验证。")
            return
        try:
            self.capture = GroupCapture(self.bot.get("appid"), self._secret,
                                        on_group=self._bridge.group.emit,
                                        on_status=self._bridge.status.emit)
            self.capture.start()
        except Exception as e:
            self.capture = None
            self._on_status("启动监听失败：%s" % e)

    def _stop_capture(self):
        if self.capture is not None:
            try:
                self.capture.stop()
            except Exception:
                pass
            self.capture = None

    def _on_status(self, s):
        self.status.setText(s or "")
        if "已就绪" in s or "已连接" in s:
            self.dot.setStyleSheet("color:#0F9D58; font-size:15px;")
        elif "异常" in s or "失败" in s or "缺少" in s:
            self.dot.setStyleSheet("color:#D93025; font-size:15px;")
        else:
            self.dot.setStyleSheet("color:#2563EB; font-size:15px;")

    def _append_openid(self, openid, event, time_text, content=""):
        openid = (openid or "").strip()
        if not openid:
            return
        if openid in self._rows:
            r = self._rows[openid]
            self.table.item(r, 2).setText((event or "") + ("　" + content if content else ""))
            self.table.item(r, 3).setText(time_text or "")
            return
        r = self.table.rowCount()
        self.table.insertRow(r)
        cb = QTableWidgetItem("")
        cb.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        cb.setCheckState(Qt.Unchecked if openid.startswith("c2c:") else Qt.Checked)
        cb.setData(Qt.UserRole, openid)
        self.table.setItem(r, 0, cb)
        self.table.setItem(r, 1, QTableWidgetItem(openid))
        self.table.setItem(r, 2, QTableWidgetItem((event or "") + ("　" + content if content else "")))
        self.table.setItem(r, 3, QTableWidgetItem(time_text or ""))
        self.table.item(r, 1).setToolTip(openid)
        if content:
            self.table.item(r, 2).setToolTip(content)
        self._rows[openid] = r
        self.count_label.setText("已捕获 %d 个对象，请核对并勾选；点击「绑定所选对象」保存。" % len(self._rows))
        self.add_btn.setEnabled(True)

    def _on_group(self, ev):
        self._append_openid(ev.get("openid"), ev.get("event") or "", ev.get("time") or "",
                            ev.get("content") or "")

    def _on_manual(self):
        oid = self.manual_edit.text().strip()
        if not oid.isalnum() or not oid.isascii():
            return widgets.warn(self, "输入错误", "这里只接受群标识。个人请通过私聊绑定。")
        self._append_openid(oid, "手动输入", time.strftime("%Y-%m-%d %H:%M:%S"))
        self.manual_edit.clear()

    def _accept_selected(self):
        selected = []
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it is not None and it.checkState() == Qt.Checked:
                selected.append(it.data(Qt.UserRole))
        if not selected:
            widgets.warn(self, "未选择接收对象", "请至少勾选一个接收对象。")
            return
        self.selected_openids = selected
        self.accept()

    def done(self, r):
        self._stop_capture()
        super().done(r)


# ====================================================================== 测试发送
class TestDialog(QDialog):
    """按机器人/群/直播间发送测试通知（文字、开播图文、动态卡片）。"""

    def __init__(self, store, engine, parent=None, preset_bot_id=None, preset_room_id=None):
        super().__init__(parent)
        self.store = store
        self.engine = engine
        self.setWindowTitle("发送测试通知")
        self.setMinimumWidth(600)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 18)
        v.setSpacing(9)
        v.addWidget(widgets.label("发送测试通知", "pagetitle"))
        v.addWidget(widgets.label("测试将发送真实消息，请先确认目标。私聊绑定成功后仍需测试主动推送权限。",
                                  "hint", wrap=True))
        f = QFormLayout()
        f.setSpacing(8)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.bot_combo = QComboBox()
        for b in store.config.get("bots", []):
            self.bot_combo.addItem("%s%s" % (b.get("name") or "未命名机器人",
                                             "（已停用）" if not b.get("enabled", True) else ""),
                                   b.get("id"))
        self.group_combo = QComboBox()
        self.room_combo = QComboBox()
        f.addRow(_field_label("机器人"), self.bot_combo)
        f.addRow(_field_label("接收对象"), self.group_combo)
        f.addRow(_field_label("测试直播间"), self.room_combo)
        v.addLayout(f)
        self.hint = widgets.label("", "hint")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)

        self.text_edit = QLineEdit("【测试】海月Fairy 连接测试，收到请忽略。")
        v.addWidget(_field_label("测试文字内容"))
        v.addWidget(self.text_edit)

        row = QHBoxLayout()
        self.btn_text = widgets.button("测试主动推送")
        self.btn_cover = widgets.button("发送测试开播图文")
        self.btn_text.clicked.connect(self._send_text)
        self.btn_cover.clicked.connect(self._send_cover)
        row.addWidget(self.btn_text)
        row.addWidget(self.btn_cover)
        v.addLayout(row)

        v.addWidget(widgets.hline())
        v.addWidget(_field_label("发送测试动态（卡片图 + 文案合并为一条）"))
        drow = QHBoxLayout()
        self.dyn_edit = QLineEdit()
        self.dyn_edit.setPlaceholderText("动态 ID；留空 = 自动取该 UP 最新一条动态")
        self.btn_dyn = widgets.button("发送测试动态卡片", "primary")
        self.btn_dyn.clicked.connect(self._send_dynamic)
        drow.addWidget(self.dyn_edit, 1)
        drow.addWidget(self.btn_dyn)
        v.addLayout(drow)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#6C7A80;")
        v.addWidget(self.status)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        close = widgets.button("关闭")
        close.clicked.connect(self.accept)
        bottom.addWidget(close)
        v.addLayout(bottom)
        self.bot_combo.currentIndexChanged.connect(self._rebuild)
        preset_room_id = preset_room_id
        if preset_room_id:
            idx = self.room_combo.findData(preset_room_id)
            if idx >= 0:
                self.room_combo.setCurrentIndex(idx)
        self._rebuild()

    def _rebuild(self, *_):
        bid = self.bot_combo.currentData()
        self.group_combo.clear()
        for g in self.store.config.get("groups", []):
            if g.get("bot_id") == bid:
                self.group_combo.addItem(("个人 · " if g["openid"].startswith("c2c:") else "群 · ") + "%s · …%s" % (g.get("name") or "QQ 群",
                                                       (g.get("openid") or "")[-6:]), g.get("id"))
        self.room_combo.clear()
        for r in self.store.config.get("rooms", []):
            if r.get("bot_id") == bid:
                self.room_combo.addItem("%s · %s" % (r.get("room_id"), r.get("up_name") or "UP"),
                                        r.get("id"))
        has_bot = bool(bid)
        has_group = self.group_combo.count() > 0
        has_room = self.room_combo.count() > 0
        self.btn_text.setEnabled(has_bot and has_group)
        self.btn_cover.setEnabled(has_bot and has_group and has_room)
        self.btn_dyn.setEnabled(has_bot and has_group and has_room)
        if not has_bot:
            self.hint.setText("还没有机器人，请先在「机器人」页添加。")
        elif not has_group:
            self.hint.setText("该机器人还没有绑定接收对象，请先在「接收对象」页捕获。")
        elif not has_room:
            self.hint.setText("该机器人还没有负责的直播间；文字测试仍可用。")
        else:
            self.hint.setText("OK：测试将发送到所选接收对象。开播测试会调用直播间当前封面；动态测试会截图。")

    def _set_status(self, text, color="#6C7A90"):
        self.status.setStyleSheet("color:%s;" % color)
        self.status.setText(text)

    def _busy(self, btn):
        self._set_status("正在发送，请稍候…", "#6C7A90")
        return btn

    def _ok(self, msg):
        self._set_status(msg, "#0B7A46")

    def _err(self, exc):
        self._set_status("发送失败：" + error_text(exc), "#B42318")

    def _send_text(self):
        b, g = self.bot_combo.currentData(), self.group_combo.currentData()
        text = self.text_edit.text().strip() or "【测试】海月Fairy 连接测试"
        btn = self._busy(self.btn_text)
        run_async(lambda: self.engine.test_send_text(b, g, text),
                  lambda _r: self._ok("测试文字发送成功，请到相应的 QQ 会话查看。"),
                  self._err, busy=btn)

    def _send_cover(self):
        b, g, r = (self.bot_combo.currentData(), self.group_combo.currentData(),
                   self.room_combo.currentData())
        btn = self._busy(self.btn_cover)
        run_async(lambda: self.engine.test_send_cover(b, g, r),
                  lambda _r: self._ok("开播图文测试已发送（图片在前、文案在后，一条消息）。"),
                  self._err, busy=btn)

    def _send_dynamic(self):
        b, g, r = (self.bot_combo.currentData(), self.group_combo.currentData(),
                   self.room_combo.currentData())
        did = self.dyn_edit.text().strip() or None
        btn = self._busy(self.btn_dyn)

        def work():
            return self.engine.test_send_dynamic(b, g, r, did)

        run_async(work, lambda rec: self._ok("动态卡片测试已发送，动态 ID：%s。" % rec),
                  self._err, busy=btn)
