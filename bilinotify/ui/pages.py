# -*- coding: utf-8 -*-
"""主界面页面：仪表盘、直播间、机器人、接收对象。"""
import time
import uuid

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QFrame,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..core.models import close_enabled
from ..core.models import (bot_by_id, group_by_id, room_by_id, target_groups)
from ..core.qq import QQClient
from . import widgets
from .dialogs import BotDialog, GroupCaptureDialog, RoomDialog, TestDialog, error_text
from .workers import run_async


# ====================================================================== 通用
def _table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setFocusPolicy(Qt.NoFocus)
    t.setShowGrid(False)
    t.setWordWrap(False)
    t.verticalHeader().setDefaultSectionSize(50)
    t.horizontalHeader().setHighlightSections(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.horizontalHeader().setMinimumSectionSize(60)
    return t


def _cell_widget(*labels_or_stretch):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(8, 4, 8, 4)
    h.setSpacing(6)
    for x in labels_or_stretch:
        if x is None:
            h.addStretch(1)
        elif isinstance(x, QWidget):
            h.addWidget(x)
        else:
            h.addWidget(widgets.label(str(x)))
    return w


def _badge_cell(text, kind="gray"):
    return _cell_widget(widgets.label(text, badge=kind))


def _actions(*pairs):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(4, 2, 4, 2)
    h.setSpacing(2)
    for text, slot, kind in pairs:
        b = widgets.button(text, kind or "link")
        b.clicked.connect(slot)
        h.addWidget(b)
    h.addStretch(1)
    return w


def _set_widths(table, widths):
    for i, w in enumerate(widths):
        if w is None:
            table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Stretch)
        else:
            table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            table.setColumnWidth(i, w)


def _bold(text):
    lb = widgets.label(text)
    lb.setStyleSheet("font-weight:600; color:#1B2C49;")
    return lb


def _two_line(title, sub="", tooltip=""):
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(8, 4, 8, 4)
    v.setSpacing(1)
    v.addWidget(_bold(title))
    if sub:
        sub_label = widgets.label(sub, "muted")
        if tooltip:
            sub_label.setToolTip(tooltip)
        v.addWidget(sub_label)
    return w


def _first_rows(rows, limit=8):
    return rows[:limit]


# ====================================================================== 仪表盘
class DashboardPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.store = win.store
        self.engine = win.engine
        self._sig = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)

        header = widgets.PageHeader("仪表盘", "查看通知服务的运行状态与最近检测结果")
        check = widgets.button("立即检测")
        check.setToolTip("立即检测全部启用的直播间（开播状态与最新动态）")
        check.clicked.connect(self._check_all)
        header.add_action(check)
        test = widgets.button("发送测试通知…", "primary")
        test.clicked.connect(self._test)
        header.add_action(test)
        v.addWidget(header)

        # ---- 状态卡
        hero = widgets.card()
        hh = QHBoxLayout(hero)
        hh.setContentsMargins(20, 16, 20, 16)
        left = QVBoxLayout()
        left.setSpacing(4)
        left.addWidget(widgets.label("服务状态", "metriclabel"))
        self.state_title = QLabel("—")
        self.state_title.setStyleSheet("font-size:22px; font-weight:700; color:#15233D;")
        left.addWidget(self.state_title)
        self.state_sub = widgets.label("", "hint", wrap=True)
        left.addWidget(self.state_sub)
        self.health_label = widgets.label("", "hint", wrap=True)
        left.addWidget(self.health_label)
        hh.addLayout(left, 1)
        self.state_badge = widgets.label("—", badge="gray")
        hh.addWidget(self.state_badge, 0, Qt.AlignTop)
        v.addWidget(hero)

        # ---- 指标
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        self.metrics = {}
        for key, caption in (("bots", "官方机器人"), ("groups", "接收对象"),
                             ("rooms", "监听的直播间"), ("live", "正在直播")):
            f = widgets.card()
            fv = QVBoxLayout(f)
            fv.setContentsMargins(18, 14, 18, 14)
            fv.setSpacing(2)
            num = QLabel("0")
            num.setStyleSheet("font-size:28px; font-weight:700; color:#172B4D;")
            fv.addWidget(num)
            fv.addWidget(widgets.label(caption, "metriclabel"))
            self.metrics[key] = num
            metrics.addWidget(f, 1)
        v.addLayout(metrics)

        # ---- 直播列表 + 提示
        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        live_card, live_v = widgets.card_title("正在直播", "本机检测到的直播中直播间（每 2 秒刷新）")
        self.live_host = QWidget()
        self.live_layout = QVBoxLayout(self.live_host)
        self.live_layout.setContentsMargins(0, 0, 0, 0)
        self.live_layout.setSpacing(4)
        live_v.addWidget(self.live_host)
        live_v.addStretch(1)
        bottom.addWidget(live_card, 3)

        tips_card, tips_v = widgets.card_title("配置检查", "这些项目处理后会出现在这里")
        self.tips_host = QWidget()
        self.tips_layout = QVBoxLayout(self.tips_host)
        self.tips_layout.setContentsMargins(0, 0, 0, 0)
        self.tips_layout.setSpacing(4)
        tips_v.addWidget(self.tips_host)
        tips_v.addStretch(1)
        bottom.addWidget(tips_card, 2)
        v.addLayout(bottom, 1)

    # ------------------------------------------------------------ 操作
    def _check_all(self):
        self.engine.request_poll(None, "live")
        self.engine.request_poll(None, "dynamic")
        self.win.show_toast("已请求立即检测全部启用直播间，结果稍后显示在页面上。")

    def _test(self):
        if not self.store.config.get("bots"):
            widgets.warn(self, "还没有机器人", "请先在「机器人」页添加并验证一个 QQ 官方机器人。")
            return
        if not self.store.config.get("groups"):
            widgets.warn(self, "还没有接收对象", "请先在「接收对象」页绑定至少一个接收对象。")
            return
        TestDialog(self.store, self.engine, self).exec()

    def tick(self):
        self.refresh()

    # ------------------------------------------------------------ 刷新
    def refresh(self):
        cfg = self.store.config_copy()
        state = self.store.state_copy(include_history=False)
        rooms = cfg.get("rooms", [])
        botmap = {b.get("id"): b for b in cfg.get("bots", [])}
        running = self.engine.is_running()
        live_rows = []
        active = 0
        for r in rooms:
            rs = state.get("rooms", {}).get(r.get("id"), {}) or {}
            if rs.get("live_status") == 1:
                live_rows.append((r, botmap.get(r.get("bot_id"), {}), rs))
            if r.get("enabled", True) and botmap.get(r.get("bot_id"), {}).get("enabled", True):
                active += 1
        sig = (running, len(cfg.get("bots", [])), len(cfg.get("groups", [])), len(rooms), active,
               tuple(x[0].get("id") for x in live_rows),
               tuple((x[0].get("id"), x[2].get("last_title")) for x in live_rows),
               len(cfg.get("bots", [])), len(cfg.get("groups", [])),
               tuple((b.get("id"), b.get("enabled", True)) for b in cfg.get("bots", [])),
               tuple((g.get("id"), g.get("enabled", True)) for g in cfg.get("groups", [])))
        # 每 2 秒同步数字；只有结构/状态变化时才重建列表文字
        self.metrics["bots"].setText(str(len(cfg.get("bots", []))))
        self.metrics["groups"].setText(str(len(cfg.get("groups", []))))
        self.metrics["rooms"].setText(str(len(rooms)))
        self.metrics["live"].setText(str(len(live_rows)))
        if running:
            self.state_title.setText("通知服务运行中")
            self.state_sub.setText("每隔 %s 秒检查开播/下播，每隔 %s 秒检查动态；共 %d 个启用中的直播间。"
                                   % (cfg["settings"].get("poll_interval"),
                                      cfg["settings"].get("dynamic_poll_interval"), active))
            widgets.set_badge(self.state_badge, "运行中", "green")
        else:
            self.state_title.setText("通知服务未运行")
            self.state_sub.setText("请检查「设置」或重启程序；查看「运行日志」可获得更多信息。")
            widgets.set_badge(self.state_badge, "已停止", "red")
        if hasattr(self.engine, "health"):
            status, bots = self.engine.health()
            parts = []
            if any(v[0] == "登录失效" for v in status.values()) or cfg["settings"]["dynamics"].get("_cookie_locked"):
                parts.append("B 站登录失效，请在设置中重新登录")
            for key, title in (("live", "直播"), ("dynamic", "动态")):
                records = [v for (rid, kind),v in status.items() if kind == key]
                if records:
                    errors = sum(x[0] != "正常" for x in records)
                    parts.append(title + ("异常 %d" % errors if errors else "正常") + " " +
                                 time.strftime("%H:%M:%S", time.localtime(max(x[1] for x in records))))
            unavailable = sum(bots.get(b["id"]) in ("密钥不可用", "发送异常", "验证失败") for b in cfg["bots"] if b.get("enabled", True))
            waiting = sum(len(rs.get("pending", [])) for rs in state["rooms"].values())
            parts.extend([f"待补发 {waiting}", f"异常机器人 {unavailable}"])
            self.health_label.setText("  ·  ".join(parts))
            if running and getattr(self.engine,"offline",False):
                self.state_title.setText("等待网络恢复")
                widgets.set_badge(self.state_badge, "离线", "gray")
            elif unavailable and running:
                self.state_title.setText("服务运行中，机器人异常")
                widgets.set_badge(self.state_badge, "请查看通知中心", "red")
        if sig == self._sig:
            return
        self._sig = sig

        # 正在直播
        widgets.clear_layout(self.live_layout)
        if not live_rows:
            lb = widgets.label("当前没有检测到正在直播的直播间。", "hint", wrap=True)
            self.live_layout.addWidget(lb)
        else:
            for r, b, rs in live_rows:
                row = QFrame()
                row.setStyleSheet("QFrame { background:#F7F9FD; border:1px solid #E9EEF7; border-radius:8px; }")
                rh = QHBoxLayout(row)
                rh.setContentsMargins(10, 8, 10, 8)
                dot = QLabel("●")
                dot.setStyleSheet("color:#0F9D58; font-size:16px; border:none; background:transparent;")
                rh.addWidget(dot)
                tv = QVBoxLayout()
                tv.setSpacing(1)
                tv.addWidget(_bold("%s · 直播间 %s" % (r.get("up_name") or "UP", r.get("room_id"))))
                tv.addWidget(widgets.label((rs.get("last_title") or "直播中") + " · 负责机器人：" +
                                            (b.get("name") or "—"), "hint"))
                rh.addLayout(tv, 1)
                jump = widgets.button("打开直播间", "link")
                jump.clicked.connect(lambda _=False, rid=r.get("room_id"):
                                     widgets.open_url("https://live.bilibili.com/%s" % rid))
                rh.addWidget(jump)
                self.live_layout.addWidget(row)

        # 配置检查
        widgets.clear_layout(self.tips_layout)
        tips = []
        if not cfg.get("bots"):
            tips.append("还没有绑定 QQ 官方机器人，请到「机器人」页添加。")
        if not cfg.get("groups"):
            tips.append("还没有接收对象，请到「接收对象」页捕获 group_openid。")
        if not rooms:
            tips.append("还没有直播间，请到「直播间」页填入 B 站直播间号。")
        for r in rooms:
            if r.get("enabled", True) and not target_groups(cfg, r):
                tips.append("直播间「%s」没有可用接收对象。" % (r.get("up_name") or r.get("room_id")))
        for r in rooms:
            if not (r.get("enable_dynamics", True) or r.get("enable_videos", True)):
                continue
            if not (state.get("rooms", {}).get(r.get("id"), {}) or {}).get("dynamics", {}).get("initialized"):
                tips.append("直播间「%s」的动态基线尚未建立，可在「直播间 → 编辑」里点「重建动态基线」。"
                            % (r.get("up_name") or r.get("room_id")))
                break
        from ..core import scheduler
        if scheduler.legacy_task_state() in ("running", "idle"):
            tips.append("检测到旧版计划任务 QQBotBiliNotify 仍存在，可能与新版重复发送；建议在任务计划程序中禁用它。")
        if not tips:
            tips.append("一切就绪：机器人、群与直播间配置完整。可点击「发送测试通知…」验证链路。")
        for t in tips[:6]:
            lb = widgets.label("• " + t, "hint", wrap=True)
            self.tips_layout.addWidget(lb)


# ====================================================================== 直播间
class RoomsPage(QWidget):
    HEADERS = ["UP / 直播间", "房间号", "负责机器人", "接收对象", "通知类型", "实时状态", "动态基线", "操作"]

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.store = win.store
        self.engine = win.engine
        self._sig = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        header = widgets.PageHeader("直播间", "填入 B 站直播间号即可监听；可添加多个，并为每个直播间指定负责的机器人。")
        add = widgets.button("添加直播间…", "primary")
        add.clicked.connect(self._add)
        header.add_action(add)
        v.addWidget(header)

        self.empty = widgets.label("还没有直播间。点击右上角「添加直播间…」，输入 B 站直播间号开始监听。",
                                   "hint", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(120)
        v.addWidget(self.empty)
        self.table = _table(self.HEADERS)
        self.table.setMinimumHeight(250)
        _set_widths(self.table, [None, 72, 130, 90, 110, 86, 100, 210])
        v.addWidget(self.table, 1)
        v.addWidget(widgets.label("提示：「全部群」会自动跟随负责机器人目前启用的 QQ 群；若在群组里停用了某个群，"
                                  "该直播间也会自动跳过它。", "hint", wrap=True))

    def tick(self):
        self.refresh()

    def refresh(self):
        cfg = self.store.config_copy()
        state = self.store.state_copy(include_history=False)
        rooms = cfg.get("rooms", [])
        signature = (cfg, state)
        if getattr(self, "_room_signature", None) == signature:
            return
        self._room_signature = signature
        self.empty.setVisible(not rooms)
        self.table.setVisible(bool(rooms))
        self.table.setRowCount(len(rooms))
        botmap = {b.get("id"): b for b in cfg.get("bots", [])}
        for row, r in enumerate(rooms):
            rid = r.get("id")
            rs = state.get("rooms", {}).get(rid, {}) or {}
            bot = botmap.get(r.get("bot_id"), {})
            uid = r.get("uid") or "—"
            dynamic_uid = r.get("dynamic_uid") or "—"
            uid_sub = ("UID %s" % uid) if str(uid) == str(dynamic_uid) else (
                "UID %s · 动态 %s" % (uid, dynamic_uid))
            self.table.setCellWidget(row, 0, _two_line(
                r.get("up_name") or "（尚未查询）", uid_sub,
                "UID：%s\n动态 UID：%s" % (uid, dynamic_uid)))
            self.table.setItem(row, 1, QTableWidgetItem(str(r.get("room_id") or "")))
            self.table.setItem(row, 2, QTableWidgetItem(bot.get("name") or "未绑定"))
            tg = target_groups(cfg, r)
            if r.get("all_groups", True):
                gtxt = "全部群（%d）" % len(tg)
            else:
                gtxt = "指定 %d 个对象" % len(tg)
            self.table.setItem(row, 3, QTableWidgetItem(gtxt))
            flags = []
            if r.get("enable_live", True):
                flags.append("开播")
            if close_enabled(self.store.config, r):
                flags.append("下播")
            if r.get("enable_dynamics", True):
                flags.append("动态")
            if r.get("enable_videos", r.get("enable_dynamics", True)):
                flags.append("新视频")
            self.table.setItem(row, 4, QTableWidgetItem("、".join(flags) or "未开启"))
            if not r.get("enabled", True):
                st, kind = "已停用", "gray"
            elif not bot.get("enabled", True):
                st, kind = "机器人已停用", "gray"
            else:
                st, kind = widgets.fmt_state(rs.get("live_status"))
            self.table.setCellWidget(row, 5, _badge_cell(st, kind))
            ds = rs.get("dynamics") or {}
            if not (r.get("enable_dynamics", True) or r.get("enable_videos", True)):
                btxt, bkind = "—", "gray"
            elif ds.get("initialized"):
                btxt, bkind = "基线 " + widgets.fmt_ts(ds.get("last_pub_ts")), "blue"
            else:
                btxt, bkind = "待建立", "amber"
            self.table.setCellWidget(row, 6, _badge_cell(btxt, bkind))
            self.table.setCellWidget(row, 7, _actions(
                ("编辑", lambda _=False, x=rid: self._edit(x), "link"),
                ("立即检测", lambda _=False, x=rid: self._check(x), "link"),
                ("测试", lambda _=False, x=rid: self._test(x), "link"),
                ("删除", lambda _=False, x=rid: self._delete(x), "link"),
            ))
        self._sig = self._snapshot(cfg, state)

    @staticmethod
    def _snapshot(cfg, state):
        return (len(cfg.get("rooms", [])), len(cfg.get("bots", [])), len(cfg.get("groups", [])),
                tuple((r.get("id"), r.get("bot_id"), r.get("up_name"), r.get("enabled"),
                       r.get("enable_live"), close_enabled(cfg, r), r.get("enable_dynamics"),
                       r.get("enable_videos", r.get("enable_dynamics", True)),
                       tuple((k, (r.get("at_all") or {}).get(k)) for k in ("open", "dynamic", "video")),
                       r.get("all_groups"), tuple(r.get("group_ids") or [])) for r in cfg.get("rooms", [])),
                tuple((k, (v or {}).get("live_status"),
                       ((v or {}).get("dynamics") or {}).get("initialized"),
                       ((v or {}).get("dynamics") or {}).get("last_pub_ts"))
                      for k, v in state.get("rooms", {}).items()))

    def _room(self, rid):
        return next((r for r in self.store.config.get("rooms", []) if r.get("id") == rid), None)

    def _add(self):
        d = RoomDialog(self.store, self.engine, self)
        if d.exec() == QDialog.Accepted:
            self.win.on_config_changed()
            self.engine.request_poll(d.result_room_id)
            self.win.show_toast("已添加直播间，正在立即检测…")

    def _edit(self, rid):
        r = self._room(rid)
        if not r:
            return
        d = RoomDialog(self.store, self.engine, self, r)
        if d.exec() == QDialog.Accepted:
            self.win.on_config_changed()
            self.engine.request_poll(rid)
            self.win.show_toast("直播间设置已保存，正在立即检测…")

    def _check(self, rid):
        self.engine.request_poll(rid)
        self.win.show_toast("已请求立即检测该直播间，结果会显示在实时状态中。")

    def _test(self, rid):
        r = self._room(rid)
        if not r:
            return
        TestDialog(self.store, self.engine, self, preset_bot_id=r.get("bot_id"), preset_room_id=rid).exec()

    def _delete(self, rid):
        r = self._room(rid)
        if not r:
            return
        if not widgets.confirm(self, "删除直播间",
                               "确定删除「%s」（直播间 %s）吗？\n它的通知状态与动态基线也会一并删除。"
                               % (r.get("up_name") or "未命名", r.get("room_id"))):
            return
        self.store.remove_room(rid)
        self.win.on_config_changed()
        self.win.show_toast("已删除直播间。")


# ====================================================================== 机器人
class BotsPage(QWidget):
    HEADERS = ["机器人", "主 QQ（备注）", "AppID", "Bot ID", "绑定群", "负责直播间", "状态", "操作"]

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.store = win.store
        self.engine = win.engine
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        header = widgets.PageHeader("机器人",
                                    "可绑定多个 QQ 官方机器人（可属于不同主 QQ 号），各自负责不同直播间。")
        add = widgets.button("添加机器人…", "primary")
        add.clicked.connect(self._add)
        header.add_action(add)
        v.addWidget(header)
        self.empty = widgets.label("还没有机器人。点击「添加机器人…」，在 QQ 开放平台获取 AppID 与 AppSecret。",
                                   "hint", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(120)
        v.addWidget(self.empty)
        self.table = _table(self.HEADERS)
        self.table.setMinimumHeight(250)
        _set_widths(self.table, [None, 105, 100, 150, 60, 80, 80, 190])
        v.addWidget(self.table, 1)
        v.addWidget(widgets.label("每个机器人独立验证、独立 token；「主 QQ 号」仅是本机备注，用于区分不同主号下的机器人。"
                                  " 编辑/停用机器人会立即影响它负责的直播间。", "hint", wrap=True))

    def refresh(self):
        cfg = self.store.config_copy()
        bots = cfg.get("bots", [])
        self.empty.setVisible(not bots)
        self.table.setVisible(bool(bots))
        self.table.setRowCount(len(bots))
        for row, b in enumerate(bots):
            bid = b.get("id")
            name = QWidget()
            nh = QHBoxLayout(name)
            nh.setContentsMargins(8, 3, 8, 3)
            nh.setSpacing(8)
            initial = (b.get("name") or "机")[:1]
            nh.addWidget(widgets.make_icon_label(initial, size=34))
            tv = QVBoxLayout()
            tv.setSpacing(0)
            tv.addWidget(_bold(b.get("name") or "未命名"))
            tv.addWidget(widgets.label("@" + (b.get("username") or "未验证"), "muted"))
            nh.addLayout(tv, 1)
            self.table.setCellWidget(row, 0, name)
            self.table.setItem(row, 1, QTableWidgetItem(b.get("owner_qq") or "—"))
            self.table.setItem(row, 2, QTableWidgetItem(str(b.get("appid") or "")))
            self.table.setItem(row, 3, QTableWidgetItem(b.get("bot_id") or "—"))
            ngrp = sum(1 for g in cfg.get("groups", []) if g.get("bot_id") == bid)
            nroom = sum(1 for r in cfg.get("rooms", []) if r.get("bot_id") == bid and r.get("enabled", True))
            self.table.setItem(row, 4, QTableWidgetItem(str(ngrp)))
            self.table.setItem(row, 5, QTableWidgetItem(str(nroom)))
            self.table.setCellWidget(row, 6, _badge_cell(
                "已启用" if b.get("enabled", True) else "已停用", "green" if b.get("enabled", True) else "gray"))
            self.table.setCellWidget(row, 7, _actions(
                ("编辑", lambda _=False, x=bid: self._edit(x), "link"),
                ("验证", lambda _=False, x=bid: self._verify(x), "link"),
                ("停用" if b.get("enabled", True) else "启用",
                 lambda _=False, x=bid: self._toggle(x), "link"),
                ("删除", lambda _=False, x=bid: self._delete(x), "link"),
            ))

    def _bot(self, bid):
        return bot_by_id(self.store.config, bid)

    def _add(self):
        d = BotDialog(self.store, self)
        if d.exec() == QDialog.Accepted:
            self.win.on_config_changed()
            self.win.show_toast("已添加机器人「%s」。" % d.name_edit.text().strip())

    def _edit(self, bid):
        b = self._bot(bid)
        if not b:
            return
        d = BotDialog(self.store, self, b)
        if d.exec() == QDialog.Accepted:
            self.win.on_config_changed()
            self.win.show_toast("机器人设置已更新。")

    def _verify(self, bid, btn=None):
        b = self._bot(bid)
        if not b:
            return
        try:
            secret = self.store.bot_secret(b)
        except Exception as e:
            widgets.warn(self, "无法读取 AppSecret", error_text(e))
            return
        appid = b.get("appid") or ""
        self.win.show_toast("正在验证机器人「%s」…" % (b.get("name") or ""))

        def work():
            return QQClient("verify", appid, secret).verify()

        def done(me):
            cur = self._bot(bid)
            if not cur:
                return
            me = me or {}
            cur["bot_id"] = str(me.get("id") or cur.get("bot_id") or "")
            cur["username"] = me.get("username") or cur.get("username") or ""
            cur["avatar"] = me.get("avatar") or cur.get("avatar") or ""
            cur["share_url"] = me.get("share_url") or cur.get("share_url") or ""
            self.store.save_config()
            self.win.on_config_changed()
            self.win.show_toast("验证成功：@%s" % (cur.get("username") or "机器人"))

        run_async(work, done, lambda e: widgets.warn(self, "验证失败", error_text(e)), busy=btn)

    def _toggle(self, bid):
        b = self._bot(bid)
        if not b:
            return
        b["enabled"] = not bool(b.get("enabled", True))
        self.store.save_config()
        self.win.on_config_changed()
        self.win.show_toast("机器人「%s」已%s。" % (b.get("name") or "", "启用" if b["enabled"] else "停用"))

    def _delete(self, bid):
        b = self._bot(bid)
        if not b:
            return
        ngrp = sum(1 for g in self.store.config.get("groups", []) if g.get("bot_id") == bid)
        nroom = sum(1 for r in self.store.config.get("rooms", []) if r.get("bot_id") == bid)
        if not widgets.confirm(self, "删除机器人",
                               "确定删除机器人「%s」吗？\n将同时移除它的 %d 个接收对象，并停用 %d 个负责的直播间。"
                               % (b.get("name") or "", ngrp, nroom)):
            return
        self.store.remove_bot(bid)
        self.win.on_config_changed()
        self.win.show_toast("已删除机器人及其群绑定。")


# ====================================================================== QQ 群
class GroupsPage(QWidget):
    HEADERS = ["接收者名称", "所属机器人", "接收标识", "状态", "最近捕获", "操作"]

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.store = win.store
        self.engine = win.engine
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        header = widgets.PageHeader("接收对象", "私聊绑定个人，群内 @ 绑定群。个人须在直播间中单独勾选。")
        cap = widgets.button("绑定个人或群…", "primary")
        cap.clicked.connect(self._capture)
        test = widgets.button("测试主动推送")
        test.clicked.connect(lambda: TestDialog(self.store, self.engine, self).exec())
        header.add_action(test)
        header.add_action(cap)
        v.addWidget(header)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(widgets.label("显示机器人：", "muted"))
        self.filter_combo = QComboBox()
        self.filter_combo.setMinimumWidth(220)
        self.filter_combo.currentIndexChanged.connect(lambda *_: self._rebuild_table())
        bar.addWidget(self.filter_combo)
        self.invite_copy = widgets.button("复制当前机器人邀请链接")
        self.invite_copy.clicked.connect(lambda: self._invite(False))
        bar.addWidget(self.invite_copy)
        self.invite_open = widgets.button("打开邀请链接")
        self.invite_open.clicked.connect(lambda: self._invite(True))
        bar.addWidget(self.invite_open)
        bar.addStretch(1)
        v.addLayout(bar)

        v.addWidget(widgets.label(
            "点击「绑定个人或群…」，让对方私聊机器人或在群里 @机器人。核对后勾选，绑定后请单独测试主动推送。"
            "群主需开启「机器人主动在群聊内发言」，否则推送会报 40034105。", "hint", wrap=True))
        self.empty = widgets.label("还没有接收对象。请点击右上角「绑定个人或群…」并让接收者发消息。",
                                   "hint", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(100)
        v.addWidget(self.empty)
        self.table = _table(self.HEADERS)
        self.table.setMinimumHeight(230)
        _set_widths(self.table, [None, 140, 280, 76, 115, 200])
        v.addWidget(self.table, 1)

    def refresh(self):
        cfg = self.store.config_copy()
        prev = self.filter_combo.currentData()
        self.filter_combo.blockSignals(True)
        self.filter_combo.clear()
        self.filter_combo.addItem("全部机器人", "")
        for b in cfg.get("bots", []):
            self.filter_combo.addItem("%s（%s）" % (b.get("name") or b.get("id"),
                                                     b.get("username") or "未验证"), b.get("id"))
        idx = self.filter_combo.findData(prev) if prev else 0
        self.filter_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.filter_combo.blockSignals(False)
        self._rebuild_table()

    def _rebuild_table(self):
        cfg = self.store.config_copy()
        botid = self.filter_combo.currentData() or ""
        groups = [g for g in cfg.get("groups", []) if not botid or g.get("bot_id") == botid]
        bots = {b.get("id"): b for b in cfg.get("bots", [])}
        self.empty.setVisible(not groups)
        self.table.setVisible(bool(groups))
        self.table.setRowCount(len(groups))
        for row, g in enumerate(groups):
            gid = g.get("id")
            self.table.setItem(row, 0, QTableWidgetItem(("个人 · " if g["openid"].startswith("c2c:") else "群 · ") + (g.get("name") or "未命名")))
            self.table.setItem(row, 1, QTableWidgetItem(
                (bots.get(g.get("bot_id")) or {}).get("name") or "未绑定"))
            oid = widgets.label(g.get("openid") or "", wrap=False, selectable=True)
            oid.setStyleSheet("font-family:Consolas, monospace; font-size:12px;")
            self.table.setCellWidget(row, 2, _cell_widget(oid))
            self.table.setCellWidget(row, 3, _badge_cell(
                "启用" if g.get("enabled", True) else "已停用", "green" if g.get("enabled", True) else "gray"))
            self.table.setItem(row, 4, QTableWidgetItem(g.get("last_seen") or "—"))
            self.table.setCellWidget(row, 5, _actions(
                ("重命名", lambda _=False, x=gid: self._rename(x), "link"),
                ("复制", lambda _=False, x=gid: self._copy(x), "link"),
                ("停用" if g.get("enabled", True) else "启用",
                 lambda _=False, x=gid: self._toggle(x), "link"),
                ("删除", lambda _=False, x=gid: self._delete(x), "link"),
            ))

    def _group(self, gid):
        return group_by_id(self.store.config, gid)

    def _choose_bot(self, purpose="用哪个机器人？"):
        botid = self.filter_combo.currentData() or ""
        bots = self.store.config.get("bots", [])
        if botid:
            return botid
        if not bots:
            widgets.warn(self, "还没有机器人", "请先在「机器人」页添加并验证 QQ 官方机器人。")
            return ""
        if len(bots) == 1:
            return bots[0].get("id")
        labels = ["%s（%s）" % (b.get("name") or b.get("id"), b.get("username") or "未验证") for b in bots]
        label, ok = QInputDialog.getItem(self, "选择机器人", purpose, labels, 0, False)
        if not ok:
            return ""
        return bots[labels.index(label)].get("id")

    def _capture(self):
        botid = self._choose_bot("用哪个机器人绑定个人或群？")
        if not botid:
            return
        d = GroupCaptureDialog(self.store, botid, self)
        if d.exec() != QDialog.Accepted:
            return
        added = 0
        existing = {(g.get("bot_id"), g.get("openid")) for g in self.store.config.get("groups", [])}
        count = sum(1 for g in self.store.config.get("groups", []) if g.get("bot_id") == botid)
        for openid in d.selected_openids:
            openid = (openid or "").strip()
            if not openid or (botid, openid) in existing:
                continue
            count += 1
            self.store.config["groups"].append({
                "id": "grp_%s" % uuid.uuid4().hex[:12],
                "name": ("个人 %d" if openid.startswith("c2c:") else "QQ 群 %d") % count,
                "openid": openid,
                "bot_id": botid,
                "enabled": True,
                "last_seen": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            existing.add((botid, openid))
            added += 1
        if added:
            self.store.save_config()
            self.win.on_config_changed()
            self.win.show_toast("已绑定 %d 个接收对象，可在直播间里选择接收对象。" % added)
        else:
            widgets.info(self, "没有新增对象", "选中的对象都已经添加过了。")

    def _invite(self, open_it):
        botid = self.filter_combo.currentData() or ""
        if not botid:
            botid = self._choose_bot("查看哪个机器人的邀请链接？")
        if not botid:
            return
        b = bot_by_id(self.store.config, botid) or {}
        url = b.get("share_url") or ""
        if not url:
            widgets.warn(self, "没有邀请链接",
                         "该机器人暂无 share_url。请到「机器人」页点「编辑」重新验证，或到 QQ 开放平台复制邀请链接。")
            return
        if open_it:
            widgets.open_url(url)
        else:
            widgets.copy_safe(url)
            self.win.show_toast("已复制「%s」的邀请链接。" % (b.get("name") or "机器人"))

    def _rename(self, gid):
        g = self._group(gid)
        if not g:
            return
        name, ok = QInputDialog.getText(self, "修改备注", "显示名称（仅本机备注）：", text=g.get("name") or "")
        name = name.strip()
        if ok and name:
            g["name"] = name[:50]
            self.store.save_config()
            self.win.on_config_changed()
            self.win.show_toast("接收者名称已更新。")

    def _copy(self, gid):
        g = self._group(gid)
        if not g:
            return
        widgets.copy_safe(g.get("openid") or "")
        self.win.show_toast("已复制接收标识。")

    def _toggle(self, gid):
        g = self._group(gid)
        if not g:
            return
        g["enabled"] = not bool(g.get("enabled", True))
        self.store.save_config()
        self.win.on_config_changed()
        self.win.show_toast("接收对象「%s」已%s。" % (g.get("name") or "QQ 群", "启用" if g["enabled"] else "停用"))

    def _delete(self, gid):
        g = self._group(gid)
        if not g:
            return
        if not widgets.confirm(self, "删除接收对象",
                               "确定删除「%s」吗？\n直播间将不再向该对象发送通知（若使用「全部群」会自动跳过）。"
                               % (g.get("name") or "QQ 群")):
            return
        self.store.remove_group(gid)
        self.win.on_config_changed()
        self.win.show_toast("已删除该接收对象。")
