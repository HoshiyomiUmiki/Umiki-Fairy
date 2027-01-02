# -*- coding: utf-8 -*-
"""首次启动引导：机器人 → QQ 群 → 直播间 → 浏览器 → 完成。"""
import os
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QScrollArea,
                               QStackedWidget, QTextBrowser, QVBoxLayout, QWidget)

from ..core import scheduler
from ..core.models import close_enabled
from ..core.models import default_config, target_groups
from . import widgets
from .browser_panel import BrowserSelector
from .dialogs import BotDialog, GroupCaptureDialog, RoomDialog, error_text
from .workers import run_async


STEP_TITLES = ["欢迎", "官方机器人", "接收对象", "直播间", "登录与浏览器", "完成"]


def _label_bot(b):
    return "%s · @%s · 主 QQ：%s · AppID %s" % (
        b.get("name") or "机器人", b.get("username") or "未验证",
        b.get("owner_qq") or "—", b.get("appid") or "—")


class OnboardingWizard(QDialog):
    def __init__(self, store, engine, main=None, start_step=0):
        super().__init__(main)
        self.store = store
        self.engine = engine
        self.main = main
        self.setWindowTitle("首次使用引导 · B 站开播通知")
        self.setMinimumSize(960, 680)
        self.resize(1020, 720)
        from .icon import app_icon
        self.setWindowIcon(app_icon())

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # ---------------- 左侧步骤栏
        left = QWidget()
        left.setObjectName("onboardSide")
        left.setFixedWidth(246)
        left.setStyleSheet("QWidget#onboardSide { background:#EEF3FC; border-right:1px solid #DDE6F4; }")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(22, 28, 20, 20)
        lv.setSpacing(10)
        lv.addWidget(widgets.label("B 站开播通知", "appname"))
        lv.addWidget(widgets.label("官方 QQ 机器人 · 多直播间", "appsub"))
        lv.addSpacing(18)
        self.steps_host = QWidget()
        self.steps_layout = QVBoxLayout(self.steps_host)
        self.steps_layout.setContentsMargins(0, 0, 0, 0)
        self.steps_layout.setSpacing(6)
        lv.addWidget(self.steps_host)
        lv.addStretch(1)
        tip = widgets.label("所有配置都保存在本机：\n%s\nAppSecret 使用 Windows DPAPI 加密。"
                            % str(self.store.data_dir), "hint", wrap=True)
        lv.addWidget(tip)
        body.addWidget(left)

        # ---------------- 右侧
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(30, 24, 26, 18)
        rv.setSpacing(12)
        self.heading = QLabel("")
        self.heading.setProperty("role", "pagetitle")
        rv.addWidget(self.heading)
        self.subheading = widgets.label("", "pagesub", wrap=True)
        rv.addWidget(self.subheading)

        self.stack = QStackedWidget()
        rv.addWidget(self.stack, 1)

        bottom = QHBoxLayout()
        self.cancel_btn = widgets.button("稍后设置")
        self.cancel_btn.clicked.connect(self.reject)
        bottom.addWidget(self.cancel_btn)
        bottom.addStretch(1)
        self.back_btn = widgets.button("上一步")
        self.back_btn.clicked.connect(self._back)
        bottom.addWidget(self.back_btn)
        self.next_btn = widgets.button("下一步", "primary")
        self.next_btn.clicked.connect(self._next)
        bottom.addWidget(self.next_btn)
        rv.addLayout(bottom)
        body.addWidget(right, 1)
        root.addLayout(body, 1)

        # ---------------- 页面
        self.stack.addWidget(self._wrap(self._build_welcome()))
        self.stack.addWidget(self._wrap(self._build_bots()))
        self.stack.addWidget(self._wrap(self._build_groups()))
        self.stack.addWidget(self._wrap(self._build_rooms()))
        self.stack.addWidget(self._wrap(self._build_browser()))
        self.stack.addWidget(self._wrap(self._build_finish()))

        self._first_run = not bool(store.config.get("onboarding_done"))
        self.cancel_btn.setText("稍后设置" if self._first_run else "关闭")
        self._go(start_step)

    # ------------------------------------------------------------ 公共
    def _wrap(self, widget):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(widget)
        return scroll

    def _changed(self):
        if self.main is None:
            self.engine.reload()
        if self.main is not None:
            try:
                self.main.on_config_changed()
            except Exception:
                pass

    def _go(self, step):
        step = max(0, min(len(STEP_TITLES) - 1, step))
        self.step = step
        self.stack.setCurrentIndex(step)
        self.heading.setText(STEP_TITLES[step])
        self.subheading.setText([
            "欢迎使用。接下来按步骤填入配置；之后可在主界面随时修改。",
            "添加一个或多个 QQ 官方机器人（不同主 QQ 号可同时使用）。",
            "私聊绑定个人，群内 @ 绑定群。两种方式可以混用。",
            "填入 B 站直播间号，设置负责发送的机器人与通知类型。",
            "选择用于动态卡片截图的浏览器；支持 Chrome、Edge、Firefox。",
            "确认配置并完成引导。",
        ][step])
        while self.steps_layout.count():
            item = self.steps_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for i, title in enumerate(STEP_TITLES):
            self.steps_layout.addWidget(widgets.stepper_label(
                i + 1, title, active=(i == step), done=(i < step)))
        self.back_btn.setEnabled(step > 0)
        self.next_btn.setText("完成并开始" if step == len(STEP_TITLES) - 1 else
                              ("开始配置" if step == 0 else "下一步"))
        self._refresh_step(step)

    def _refresh_step(self, step):
        if step == 1:
            self._refresh_bots()
        elif step == 2:
            self._refresh_groups()
        elif step == 3:
            self._refresh_rooms()
        elif step == 4:
            self.browser_selector.ensure_detected()
        elif step == 5:
            self._refresh_summary()

    def _back(self):
        if self.step > 0:
            self._go(self.step - 1)

    def _next(self):
        if not self._validate_step(self.step):
            return
        if self.step == len(STEP_TITLES) - 1:
            self._finish()
            return
        if self.step == 4:
            if self._save_browser_setting() is False:
                return
        self._go(self.step + 1)

    def _validate_step(self, step):
        cfg = self.store.config
        if step == 1:
            if not cfg.get("bots"):
                widgets.warn(self, "还没有机器人", "请先点击「添加官方机器人…」，验证并保存至少一个 QQ 官方机器人。")
                return False
        elif step == 2:
            if not cfg.get("groups"):
                widgets.warn(self, "还没有接收对象", "请先让接收者私聊机器人或在群内 @机器人，"
                                                   "再点击「绑定个人或群…」。捕获后点击勾选并确定。")
                return False
        elif step == 3:
            if not cfg.get("rooms"):
                widgets.warn(self, "还没有直播间", "请点击「添加直播间…」，填入 B 站直播间号并查询/保存。")
                return False
            bad = [r.get("up_name") or r.get("room_id") for r in cfg.get("rooms", [])
                   if r.get("enabled", True) and not target_groups(cfg, r)]
            if bad:
                widgets.warn(self, "有直播间没有可用接收对象",
                             "以下直播间选择的接收对象为空（或负责机器人暂无可用接收对象）：\n%s\n\n"
                             "请绑定个人或群，并在直播间编辑页选择接收对象。"
                             % "、".join(str(x) for x in bad))
                return False
        return True

    # ------------------------------------------------------------ 0 欢迎
    def _build_welcome(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 10, 6, 10)
        v.setSpacing(14)
        title = QLabel("让每一次开播，都被群里看到")
        title.setStyleSheet("font-size:26px; font-weight:700; color:#15233D;")
        v.addWidget(title)
        v.addWidget(widgets.label(
            "这个程序基于你之前的 B 站通知脚本重制：支持多个直播间、多个 QQ 官方机器人，"
            "每个直播间可指定由哪个机器人发送；开播、下播和动态都会合并成单条消息（图片在前、文字在后）。",
            "hint", wrap=True))
        for title_text, body in [
            ("绑定机器人", "在 QQ 开放平台创建机器人，填入 AppID 与 AppSecret（会加密保存）。"),
            ("绑定接收对象", "让接收者私聊机器人或在群里 @机器人。"),
            ("添加直播间", "输入 B 站直播间号（如 12345），查询后自动得到 UP 名与动态 UID。"),
            ("选择浏览器", "自动检测 Chrome / Edge / Firefox，用于渲染动态卡片截图。"),
        ]:
            f, fv = widgets.card_title(title_text)
            fv.addWidget(widgets.label(body, "hint", wrap=True))
            v.addWidget(f)
        v.addWidget(widgets.label("提示：QQ 群主需要在群设置中开启「机器人主动在群聊内发言」，"
                                  "否则主动推送会被 QQ 拒绝（错误码 40034105）。", "hint", wrap=True))
        v.addStretch(1)
        return w

    def _build_bots(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 8, 6, 8)
        v.setSpacing(10)
        v.addWidget(widgets.label(
            "在 QQ 开放平台（q.qq.com）创建/进入机器人，在「开发设置」复制 AppID 与 AppSecret。"
            "每个机器人可对应不同主 QQ 号，互不冲突；可绑定多个。", "hint", wrap=True))
        row = QHBoxLayout()
        row.addWidget(widgets.button("打开 QQ 开放平台", tip=None))
        # 上面按钮需要连接，重新取对象
        vendor_btn = row.itemAt(0).widget()
        vendor_btn.clicked.connect(lambda: widgets.open_url("https://q.qq.com/"))
        add = widgets.button("添加官方机器人…", "primary")
        add.clicked.connect(self._add_bot)
        row.addWidget(add)
        edit = widgets.button("编辑选中…")
        edit.clicked.connect(self._edit_bot)
        row.addWidget(edit)
        delete = widgets.button("删除选中…", "danger")
        delete.clicked.connect(self._delete_bot)
        row.addWidget(delete)
        row.addStretch(1)
        v.addLayout(row)
        self.bots_list = QListWidget()
        self.bots_list.setMinimumHeight(210)
        v.addWidget(self.bots_list, 1)
        v.addWidget(widgets.label("主 QQ 号只作为本机备注，不会将 QQ 号或密码交给程序；"
                                  "真正发消息使用的是官方机器人 AppID/AppSecret。",
                                  "hint", wrap=True))
        return w

    def _refresh_bots(self):
        self.bots_list.clear()
        for b in self.store.config.get("bots", []):
            item = QListWidgetItem(_label_bot(b))
            if not b.get("enabled", True):
                item.setText(item.text() + "（已停用）")
            item.setData(Qt.UserRole, b.get("id"))
            self.bots_list.addItem(item)

    def _selected_bot(self):
        it = self.bots_list.currentItem()
        if not it:
            return None
        return next((b for b in self.store.config.get("bots", []) if b.get("id") == it.data(Qt.UserRole)), None)

    def _add_bot(self):
        d = BotDialog(self.store, self)
        if d.exec() == QDialog.Accepted:
            self._changed()
            self._refresh_bots()

    def _edit_bot(self):
        b = self._selected_bot()
        if not b:
            widgets.warn(self, "未选择", "请先在列表中选中一个机器人。")
            return
        d = BotDialog(self.store, self, b)
        if d.exec() == QDialog.Accepted:
            self._changed()
            self._refresh_bots()

    def _delete_bot(self):
        b = self._selected_bot()
        if not b:
            widgets.warn(self, "未选择", "请先在列表中选中一个机器人。")
            return
        if not widgets.confirm(self, "删除机器人",
                               "删除「%s」将同时移除它绑定的接收对象，并停用它负责的直播间。\n确定删除吗？"
                               % (b.get("name") or b.get("id"))):
            return
        self.store.remove_bot(b["id"])
        self._changed()
        self._refresh_bots()

    # ------------------------------------------------------------ 2 QQ 群
    def _build_groups(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 8, 6, 8)
        v.setSpacing(10)
        v.addWidget(widgets.label(
            "1）点击「绑定个人或群…」，等待连接就绪。\n"
            "2）个人请私聊机器人发送约定文字，群聊请邀请机器人进群并 @它。\n"
            "3）核对消息后勾选。仅绑定个人时，请在直播间编辑页手动勾选接收者。", "hint", wrap=True))
        row = QHBoxLayout()
        row.addWidget(widgets.label("当前机器人：", "muted"))
        self.grp_bot_combo = QComboBox()
        self.grp_bot_combo.setMinimumWidth(240)
        self.grp_bot_combo.currentIndexChanged.connect(lambda *_: self._refresh_group_list())
        row.addWidget(self.grp_bot_combo)
        row.addStretch(1)
        v.addLayout(row)
        row2 = QHBoxLayout()
        invite = widgets.button("复制邀请链接")
        invite.clicked.connect(self._copy_invite)
        row2.addWidget(invite)
        opn = widgets.button("打开邀请链接")
        opn.clicked.connect(self._open_invite)
        row2.addWidget(opn)
        cap = widgets.button("绑定个人或群…", "primary")
        cap.clicked.connect(self._capture_group)
        row2.addWidget(cap)
        rn = widgets.button("重命名选中…")
        rn.clicked.connect(self._rename_group)
        row2.addWidget(rn)
        rm = widgets.button("删除选中…", "danger")
        rm.clicked.connect(self._delete_group)
        row2.addWidget(rm)
        row2.addStretch(1)
        v.addLayout(row2)
        from .dialogs import TestDialog
        test = widgets.button("测试主动推送")
        test.clicked.connect(lambda: TestDialog(self.store, self.engine, self).exec())
        row.addWidget(test)
        self.groups_list = QListWidget()
        self.groups_list.setMinimumHeight(180)
        v.addWidget(self.groups_list, 1)
        v.addWidget(widgets.label("⚠ 群主必须在 QQ 的「群设置 → 聊天信息 → 群机器人 → 对应机器人 → 管理」"
                                  "中打开「机器人主动在群聊内发言」，否则开播推送会报 40034105（无权限）。",
                                  "hint", wrap=True))
        return w

    def _refresh_groups(self):
        self.grp_bot_combo.blockSignals(True)
        cur = self.grp_bot_combo.currentData()
        self.grp_bot_combo.clear()
        for b in self.store.config.get("bots", []):
            self.grp_bot_combo.addItem("%s（%s）" % (b.get("name") or b.get("id"),
                                                     b.get("username") or "未验证"), b.get("id"))
        i = self.grp_bot_combo.findData(cur)
        if i >= 0:
            self.grp_bot_combo.setCurrentIndex(i)
        self.grp_bot_combo.blockSignals(False)
        self._refresh_group_list()

    def _current_group_bot(self):
        return next((b for b in self.store.config.get("bots", [])
                     if b.get("id") == self.grp_bot_combo.currentData()), None)

    def _refresh_group_list(self):
        self.groups_list.clear()
        b = self._current_group_bot()
        if not b:
            return
        for g in self.store.config.get("groups", []):
            if g.get("bot_id") != b["id"]:
                continue
            it = QListWidgetItem("%s · %s%s" % (g.get("name") or "QQ 群", g.get("openid") or "",
                                                  "" if g.get("enabled", True) else "（已停用）"))
            it.setData(Qt.UserRole, g.get("id"))
            self.groups_list.addItem(it)

    def _copy_invite(self):
        b = self._current_group_bot()
        if not b:
            return
        url = b.get("share_url") or ""
        if not url:
            widgets.warn(self, "没有邀请链接",
                         "该机器人还没有 share_url。请先在「编辑机器人」里重新验证，或到 QQ 开放平台的机器人页面复制邀请链接。")
            return
        widgets.copy_safe(url)
        widgets.info(self, "已复制", "邀请链接已复制。打开 QQ 粘贴发送给群主/在群内打开即可邀请机器人。\n\n" + url)

    def _open_invite(self):
        b = self._current_group_bot()
        url = (b or {}).get("share_url") or ""
        if not url:
            widgets.warn(self, "没有邀请链接", "该机器人暂无 share_url，可先点「编辑选中」重新验证，或到 QQ 开放平台复制。")
            return
        widgets.open_url(url)

    def _capture_group(self):
        b = self._current_group_bot()
        if not b:
            return
        d = GroupCaptureDialog(self.store, b["id"], self)
        if d.exec() != QDialog.Accepted:
            return
        self._add_group_openids(b["id"], d.selected_openids)

    def _add_group_openids(self, bot_id, openids):
        added = 0
        existing = {(g.get("bot_id"), g.get("openid")) for g in self.store.config.get("groups", [])}
        count = sum(1 for g in self.store.config.get("groups", []) if g.get("bot_id") == bot_id)
        for openid in openids:
            openid = (openid or "").strip()
            if not openid or (bot_id, openid) in existing:
                continue
            count += 1
            self.store.config["groups"].append({
                "id": "grp_%s" % __import__("uuid").uuid4().hex[:12],
                "name": ("个人 %d" if openid.startswith("c2c:") else "QQ 群 %d") % count,
                "openid": openid,
                "bot_id": bot_id,
                "enabled": True,
                "last_seen": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            existing.add((bot_id, openid))
            added += 1
        if added:
            self.store.save_config()
            self._changed()
        self._refresh_group_list()
        if added == 0:
            widgets.info(self, "没有新增对象", "选中的对象都已经添加过了。")
        else:
            widgets.info(self, "已添加群", "已绑定 %d 个接收对象。" % added)

    def _selected_group(self):
        it = self.groups_list.currentItem()
        if not it:
            return None
        return next((g for g in self.store.config.get("groups", []) if g.get("id") == it.data(Qt.UserRole)), None)

    def _rename_group(self):
        from PySide6.QtWidgets import QInputDialog
        g = self._selected_group()
        if not g:
            widgets.warn(self, "未选择", "请先选中一个对象。")
            return
        name, ok = QInputDialog.getText(self, "修改备注", "显示名称（仅本机备注）：", text=g.get("name") or "")
        name = name.strip()
        if ok and name:
            g["name"] = name[:50]
            self.store.save_config()
            self._changed()
            self._refresh_group_list()

    def _delete_group(self):
        g = self._selected_group()
        if not g:
            widgets.warn(self, "未选择", "请先选中一个对象。")
            return
        if not widgets.confirm(self, "删除接收对象", "删除「%s」后，直播间将不再向该对象发送通知。确定吗？" % (g.get("name") or "QQ 群")):
            return
        self.store.remove_group(g["id"])
        self._changed()
        self._refresh_group_list()

    # ------------------------------------------------------------ 3 直播间
    def _build_rooms(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 8, 6, 8)
        v.setSpacing(10)
        v.addWidget(widgets.label(
            "填入 B 站直播间号（浏览器地址 live.bilibili.com/后面的数字，如 12345），点击「添加直播间…」后"
            "可「查询直播间」自动填入 UP 名与动态 UID。可添加多个直播间，并可指定每个直播间由哪个机器人负责发送。",
            "hint", wrap=True))
        row = QHBoxLayout()
        add = widgets.button("添加直播间…", "primary")
        add.clicked.connect(self._add_room)
        row.addWidget(add)
        edit = widgets.button("编辑选中…")
        edit.clicked.connect(self._edit_room)
        row.addWidget(edit)
        rm = widgets.button("删除选中…", "danger")
        rm.clicked.connect(self._delete_room)
        row.addWidget(rm)
        row.addStretch(1)
        v.addLayout(row)
        self.rooms_list = QListWidget()
        self.rooms_list.setMinimumHeight(220)
        v.addWidget(self.rooms_list, 1)
        v.addWidget(widgets.label("开播/下播由直播轮询发送；动态与新视频通知需在直播间编辑框里指定动态 UID"
                                  "（查询直播间会自动填入），并可使用浏览器截图。可在编辑框中单独开启/关闭某类提醒，"
                                  "以及覆盖全局的 @全体 设置。", "hint", wrap=True))
        return w

    def _refresh_rooms(self):
        self.rooms_list.clear()
        bots = {b.get("id"): b for b in self.store.config.get("bots", [])}
        for r in self.store.config.get("rooms", []):
            b = bots.get(r.get("bot_id"), {})
            flags = []
            if r.get("enable_live", True):
                flags.append("开播")
            if close_enabled(self.store.config, r):
                flags.append("下播")
            if r.get("enable_dynamics", True):
                flags.append("动态")
            if r.get("enable_videos", r.get("enable_dynamics", True)):
                flags.append("新视频")
            text = "%s · 直播间 %s · 机器人：%s · %s%s" % (
                r.get("up_name") or "未查询", r.get("room_id"), b.get("name") or "未绑定",
                "/".join(flags) or "未开启通知", "" if r.get("enabled", True) else "（已停用）")
            it = QListWidgetItem(text)
            it.setData(Qt.UserRole, r.get("id"))
            self.rooms_list.addItem(it)

    def _selected_room(self):
        it = self.rooms_list.currentItem()
        if not it:
            return None
        return next((r for r in self.store.config.get("rooms", []) if r.get("id") == it.data(Qt.UserRole)), None)

    def _add_room(self):
        bot_id = self.grp_bot_combo.currentData() if hasattr(self, "grp_bot_combo") else None
        d = RoomDialog(self.store, self.engine, self, None, bot_id)
        if d.exec() == QDialog.Accepted:
            self._changed()
            self._refresh_rooms()

    def _edit_room(self):
        r = self._selected_room()
        if not r:
            widgets.warn(self, "未选择", "请先选中一个直播间。")
            return
        d = RoomDialog(self.store, self.engine, self, r)
        if d.exec() == QDialog.Accepted:
            self._changed()
            self._refresh_rooms()

    def _delete_room(self):
        r = self._selected_room()
        if not r:
            widgets.warn(self, "未选择", "请先选中一个直播间。")
            return
        if not widgets.confirm(self, "删除直播间",
                               "删除「%s」会同时移除它的轮询状态（基线会丢失）。确定吗？" % (r.get("up_name") or r.get("room_id"))):
            return
        self.store.remove_room(r["id"])
        self._changed()
        self._refresh_rooms()

    # ------------------------------------------------------------ 4 浏览器
    def _build_browser(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 8, 6, 8)
        v.setSpacing(10)
        v.addWidget(widgets.label(
            "动态通知会优先把 B 站动态渲染成卡片（长图）再发送。程序会优先尝试 Chrome，其次 Edge，最后 Firefox；"
            "也可手动指定。截图失败时会自动降级为原图或纯文字，通知仍会送达。",
            "hint", wrap=True))
        from .login import LoginPanel
        self.login_panel = LoginPanel(self.store)
        v.addWidget(widgets.label("B 站登录与 Cookie（可选）", "sectiontitle"))
        v.addWidget(self.login_panel)
        self.browser_selector = BrowserSelector()
        v.addWidget(self.browser_selector)
        v.addWidget(widgets.label(
            "如果自动检测不到：点「自动检测浏览器」刷新，或选择「手动指定可执行文件…」。"
            "此步可先保持自动选择，完成后再到「设置 → 浏览器」里更改。", "hint", wrap=True))
        v.addStretch(1)
        return w

    def _save_browser_setting(self):
        val = self.browser_selector.value()
        path = val.get("path") or ""
        if path and not os.path.isfile(path):
            widgets.warn(self, "浏览器路径无效", "找不到所选浏览器程序：\n%s" % path)
            return False
        if not path and val.get("provider"):
            # 选择了某个浏览器但路径为空（理论不会发生）
            val = {"provider": "", "path": ""}
        cfg = self.store.config
        cfg["settings"]["dynamics"]["bili_cookie"] = self.login_panel.value()
        cfg["settings"]["dynamics"].pop("_cookie_locked", None)
        cfg["settings"]["browser"] = {"provider": val.get("provider") or "", "path": path}
        self.store.save_config()
        self._changed()
        return True

    # ------------------------------------------------------------ 5 完成
    def _build_finish(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 8, 6, 8)
        v.setSpacing(12)
        self.summary = QTextBrowser()
        self.summary.setOpenExternalLinks(True)
        self.summary.setStyleSheet("QTextBrowser { background:#FFFFFF; border:1px solid #E4E8F0; border-radius:10px; padding:10px; }")
        self.summary.setMinimumHeight(250)
        v.addWidget(self.summary, 1)
        self.autostart_check = QCheckBox("开机自动启动，并最小化到系统托盘")
        v.addWidget(self.autostart_check)
        v.addWidget(widgets.label(
            "完成后程序会立即开始轮询。你可以在主界面「直播间」页手动触发检测、点击「发送测试通知」验证 发送链路。"
            "随时可在「设置」里重新绑定其它官方 QQ 机器人（可添加多个，对应不同主 QQ 号）。",
            "hint", wrap=True))
        return w

    def _refresh_summary(self):
        cfg = self.store.config
        s = cfg["settings"]
        browser = s.get("browser") or {}
        if browser.get("path"):
            btxt = "%s（%s）" % (browser.get("provider") or "手动", browser["path"])
        else:
            btxt = "自动选择（Chrome → Edge → Firefox）"
        rooms = "".join("<li>%s（直播间 %s）— 机器人：%s</li>" % (
            r.get("up_name") or "未查询", r.get("room_id"),
            next((b.get("name") or b.get("id") for b in cfg.get("bots", []) if b.get("id") == r.get("bot_id")), "未绑定"))
            for r in cfg.get("rooms", [])) or "<li>（未添加）</li>"
        bots = "".join("<li>%s — @%s（主 QQ：%s）</li>" % (
            b.get("name"), b.get("username") or "未验证", b.get("owner_qq") or "—")
            for b in cfg.get("bots", [])) or "<li>（未添加）</li>"
        groups = "".join("<li>%s — %s</li>" % (g.get("name"), g.get("openid"))
                         for g in cfg.get("groups", [])) or "<li>（未添加）</li>"
        self.summary.setHtml(
            "<h3 style='margin:4px 0 8px 0;'>配置摘要</h3>"
            "<b>机器人（%d）</b><ul>%s</ul>"
            "<b>接收对象（%d）</b><ul>%s</ul>"
            "<b>直播间（%d）</b><ul>%s</ul>"
            "<b>浏览器：</b>%s<br><br>"
            "<b>轮询间隔：</b>直播 %s 秒 / 动态 %s 秒<br>"
            "<b>数据目录：</b>%s"
            % (len(cfg.get("bots", [])), bots, len(cfg.get("groups", [])), groups,
               len(cfg.get("rooms", [])), rooms, btxt, s.get("poll_interval"),
               s.get("dynamic_poll_interval"), str(self.store.data_dir)))
        self.autostart_check.setChecked(scheduler.is_autostart_enabled())

    def _finish(self):
        cfg = self.store.config
        cfg["onboarding_done"] = True
        want = self.autostart_check.isChecked()
        ok, msg = scheduler.set_autostart(want)
        if want and not ok:
            widgets.warn(self, "开机自启设置失败",
                         "无法写入开机启动项（程序仍可正常运行）：\n%s" % msg)
            cfg["settings"]["autostart"] = False
        else:
            cfg["settings"]["autostart"] = bool(want)
        self.store.save_config()
        self._changed()
        try:
            self.engine.reload()
            if not self.engine.is_running():
                self.engine.start()
        except Exception as e:
            widgets.warn(self, "启动通知引擎失败", "配置已保存，但启动轮询失败：\n%s" % error_text(e))
        self.accept()
