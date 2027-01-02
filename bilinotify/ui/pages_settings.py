# -*- coding: utf-8 -*-
"""主界面页面：运行日志、设置、帮助。"""
import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDoubleSpinBox, QFormLayout, QGroupBox,
                               QHBoxLayout, QLineEdit, QMessageBox, QPlainTextEdit, QScrollArea,
                               QSpinBox, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from ..core import scheduler
from ..core.logutil import LogTail
from ..core.models import DEFAULT_TEMPLATES, validate_config
from . import widgets
from .browser_panel import BrowserSelector
from .dialogs import error_text


def _scroll(widget):
    s = QScrollArea()
    s.setWidgetResizable(True)
    s.setWidget(widget)
    return s


def _spin(lo, hi, suffix=""):
    s = QSpinBox()
    s.setRange(lo, hi)
    if suffix:
        s.setSuffix(suffix)
    s.setMinimumWidth(150)
    return s


def _dspin(lo, hi, suffix=""):
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setSingleStep(0.5)
    s.setDecimals(1)
    if suffix:
        s.setSuffix(suffix)
    s.setMinimumWidth(150)
    return s


# ====================================================================== 日志
class LogsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._last = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        header = widgets.PageHeader("运行日志", "查看最近 500 行日志；排查机器人、群与浏览器问题时先看这里。")
        refresh = widgets.button("刷新")
        refresh.clicked.connect(lambda: self.refresh(force=True))
        header.add_action(refresh)
        opendir = widgets.button("打开数据目录")
        opendir.clicked.connect(lambda: widgets.open_path(str(self.win.store.data_dir)))
        header.add_action(opendir)
        v.addWidget(header)
        self.path_label = widgets.label("", "hint", wrap=True, selectable=True)
        v.addWidget(self.path_label)
        self.view = QPlainTextEdit()
        self.view.setObjectName("logview")
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.view.setMinimumHeight(300)
        v.addWidget(self.view, 1)
        self.footer = widgets.label("", "hint")
        v.addWidget(self.footer)

    def refresh(self, force=False):
        path = getattr(self.win, "log_path", "") or ""
        self.path_label.setText("日志文件：%s" % (path or "（未设置日志路径）"))
        if not hasattr(self, "_tail"):
            self._tail = LogTail()
        text = self._tail.read(path) if path else ""
        if text == self._last and not force:
            return
        self._last = text
        sb = self.view.verticalScrollBar()
        was_bottom = sb.value() >= sb.maximum() - 4
        old = sb.value()
        self.view.setPlainText(text if text else "（暂无日志）")
        if was_bottom or force:
            sb.setValue(sb.maximum())
        else:
            sb.setValue(min(old, sb.maximum()))
        self.footer.setText("共显示 %d 行 · 每 2 秒自动刷新" % (len(text.splitlines()) if text else 0))

    def tick(self):
        self.refresh()


# ====================================================================== 设置
class SettingsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.store = win.store
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        header = widgets.PageHeader("设置", "修改轮询、通知模板、浏览器等选项。修改后请点击「保存设置」。")
        save = widgets.button("保存设置", "primary")
        save.clicked.connect(self._save)
        header.add_action(save)
        v.addWidget(header)

        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)
        self.tabs.addTab(_scroll(self._tab_general()), "常规")
        self.tabs.addTab(_scroll(self._tab_notify()), "通知与模板")
        self.tabs.addTab(_scroll(self._tab_browser()), "浏览器")
        self.tabs.addTab(_scroll(self._tab_data()), "数据与高级")

    # ------------------------------------------------------------ 常规
    def _tab_general(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(12)
        f = QFormLayout()
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        f.setSpacing(12)
        self.poll_spin = _spin(5, 3600, " 秒")
        self.dyn_poll_spin = _spin(30, 3600, " 秒")
        f.addRow("直播轮询间隔", self.poll_spin)
        f.addRow("动态轮询间隔", self.dyn_poll_spin)
        v.addLayout(f)
        v.addWidget(widgets.label(
            "直播轮询会检查所有启用直播间的开播/下播状态；动态轮询只在已开启「动态」的直播间执行。"
            "推荐直播 10 秒、动态 60 秒。间隔过短会增加 B 站接口与日志压力。", "hint", wrap=True))
        login_box = QGroupBox("B 站登录与 Cookie")
        from .login import LoginPanel
        self.login_panel = LoginPanel(self.store)
        self.cookie_edit = self.login_panel.edit
        layout = QVBoxLayout(login_box)
        layout.addWidget(self.login_panel)
        v.addWidget(login_box)
        box = QGroupBox("启动与托盘")
        bv = QVBoxLayout(box)
        self.start_min_cb = QCheckBox("启动时最小化到系统托盘（适合开机自启）")
        self.min_tray_cb = QCheckBox("点击关闭按钮时最小化到系统托盘（而不是退出程序）")
        self.autostart_cb = QCheckBox("随 Windows 启动自动启动（当前用户，无需管理员权限）")
        bv.addWidget(self.start_min_cb)
        bv.addWidget(self.min_tray_cb)
        bv.addWidget(self.autostart_cb)
        v.addWidget(box)
        v.addWidget(widgets.label(
            "自启动会写入注册表 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 下以 Umiki-Fairy-Dev- 开头的独立项。"
            "托盘图标单击/双击可恢复主窗口，右键可退出。", "hint", wrap=True))
        v.addStretch(1)
        return w

    # ------------------------------------------------------------ 通知
    def _tab_notify(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(12)
        box = QGroupBox("通知方式")
        bv = QVBoxLayout(box)
        self.close_default = QCheckBox("默认发送下播通知（可在各直播间单独设置）")
        bv.addWidget(self.close_default)
        self.send_cover_cb = QCheckBox("开播/下播通知附带直播间封面图")
        self.combine_cb = QCheckBox("图文合并为一条消息（图片在前、文字在后）")
        self.screenshot_cb = QCheckBox("动态通知优先使用浏览器渲染的动态卡片长图")
        self.skip_live_cb = QCheckBox("跳过「B 站开播后自动发布的直播动态」（DYNAMIC_TYPE_LIVE_RCMD）")
        for cb in (self.send_cover_cb, self.combine_cb, self.screenshot_cb, self.skip_live_cb):
            bv.addWidget(cb)
        v.addWidget(box)

        box_at = QGroupBox("提醒时 @全体成员（全局默认）")
        av = QVBoxLayout(box_at)
        av.addWidget(widgets.label(
            "开/关只影响之后的提醒。需把机器人设为群管理员，且同一群每日最多 @全体 一次；"
            "提醒发送前会占用当日额度，发送失败会自动降级成不带 @ 的普通提醒。"
            "单个直播间可在「编辑直播间」中单独覆盖这些开关（下播提醒不会 @全体）。",
            "hint", wrap=True))
        self.at_open_cb = QCheckBox("开播提醒时 @全体")
        self.at_dynamic_cb = QCheckBox("动态提醒时 @全体")
        self.at_video_cb = QCheckBox("新视频提醒时 @全体")
        for cb in (self.at_open_cb, self.at_dynamic_cb, self.at_video_cb):
            av.addWidget(cb)
        v.addWidget(box_at)

        box2 = QGroupBox("动态参数")
        f = QFormLayout(box2)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        f.setSpacing(10)
        self.max_images_spin = _spin(1, 9)
        self.max_per_cycle_spin = _spin(1, 20)
        self.feed_retries_spin = _spin(1, 10)
        self.retry_delay_spin = _dspin(0.5, 30, " 秒")
        self.backoff_spin = _spin(60, 7200, " 秒")
        f.addRow("卡片最多图片数", self.max_images_spin)
        f.addRow("每轮最多发送动态数", self.max_per_cycle_spin)
        f.addRow("动态 feed 重试次数", self.feed_retries_spin)
        f.addRow("动态重试间隔", self.retry_delay_spin)
        f.addRow("412 退避时间", self.backoff_spin)
        v.addWidget(box2)

        box3 = QGroupBox("通知模板")
        tv = QVBoxLayout(box3)
        tv.setSpacing(8)
        tv.addWidget(widgets.label(
            "默认使用普通文字。用双星号包住要加粗的部分，例如 **开播提醒** 或 **{title}**，去掉星号即可恢复。"
            "加粗仅作用于消息文案，回退到纯文本时显示普通文字。\n"
            "通用　{name} UP 主昵称。每个模板都需要填写内容。\n"
            "开播　{title} 直播标题，{room_id} 直播间号。　下播　{duration} 本次直播时长。\n"
            "动态和新视频　{action} 发布动作（如“发布了新视频”），{title} 动态或视频标题，{text} 动态正文或投稿附言（有则显示）。\n"
            "{id} 动态编号，{link} 动态详情页链接，{jump_url} 视频或内容跳转链接（有则显示）。",
            "hint", wrap=True))
        actions = QHBoxLayout()
        actions.addStretch()
        reset = widgets.button("初始化模板", tip="将四份通知模板恢复为默认格式，保存设置后生效")
        reset.clicked.connect(self._reset_templates)
        actions.addWidget(reset)
        tv.addLayout(actions)
        self.open_edit = self._template_edit()
        self.close_edit = self._template_edit()
        self.dynamic_edit = self._template_edit()
        self.video_edit = self._template_edit()
        for caption, edit in (("开播模板", self.open_edit), ("下播模板", self.close_edit),
                              ("动态模板", self.dynamic_edit), ("新视频模板", self.video_edit)):
            tv.addWidget(widgets.label(caption, "muted"))
            tv.addWidget(edit)
        v.addWidget(box3)
        v.addStretch(1)
        return w

    def _reset_templates(self):
        dialog = QMessageBox(QMessageBox.Question, "初始化模板",
                             "是否将开播、下播、动态和新视频模板恢复为默认格式？",
                             QMessageBox.Yes | QMessageBox.No, self)
        dialog.setInformativeText("当前编辑内容将被替换，其他设置不变。点击「保存设置」后生效。")
        dialog.button(QMessageBox.Yes).setText("是")
        dialog.button(QMessageBox.No).setText("否")
        dialog.setDefaultButton(QMessageBox.No)
        dialog.setEscapeButton(QMessageBox.No)
        if dialog.exec() != QMessageBox.Yes:
            return
        for kind, editor in (("open", self.open_edit), ("close", self.close_edit),
                             ("dynamic", self.dynamic_edit), ("video", self.video_edit)):
            editor.setPlainText(DEFAULT_TEMPLATES[kind])
        self.win.show_toast("已恢复四份模板，请点击「保存设置」使其生效。")

    @staticmethod
    def _template_edit():
        e = QPlainTextEdit()
        e.setMinimumHeight(68)
        e.setMaximumHeight(110)
        return e

    # ------------------------------------------------------------ 浏览器
    def _tab_browser(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(12)
        v.addWidget(widgets.label(
            "自动检测已安装的 Chrome、Edge、Firefox（常见安装路径 + App Paths 注册表），可自动选择或手动指定。"
            "点击「测试截图」会用所选浏览器为示例卡片渲染一张图。", "hint", wrap=True))
        self.browser_selector = BrowserSelector()
        v.addWidget(self.browser_selector)
        box = QGroupBox("说明")
        bv = QVBoxLayout(box)
        bv.addWidget(widgets.label(
            "动态通知的卡片截图使用浏览器无头模式，不需要你打开浏览器窗口。渲染失败会自动降级为原始图片或纯文字；"
            "开播/下播通知不依赖浏览器。浏览器升级后如果路径变化，回到这里点「自动检测浏览器」即可。",
            "hint", wrap=True))
        v.addWidget(box)
        v.addStretch(1)
        return w

    # ------------------------------------------------------------ 数据
    def _tab_data(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        v.addWidget(widgets.label("数据目录", "sectiontitle"))
        self.data_dir_label = widgets.label("", "hint", wrap=True, selectable=True)
        v.addWidget(self.data_dir_label)
        row = QHBoxLayout()
        b1 = widgets.button("打开数据目录")
        b1.clicked.connect(lambda: widgets.open_path(str(self.store.data_dir)))
        row.addWidget(b1)
        b2 = widgets.button("打开日志文件")
        b2.clicked.connect(lambda: widgets.open_path(getattr(self.win, "log_path", "")))
        row.addWidget(b2)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(widgets.label(
            "config.json 保存机器人、群、直播间与设置；state.json 保存开播状态、动态基线与待补发队列。"
            "AppSecret 经 Windows DPAPI 加密，仅当前 Windows 用户可解密；分享配置前请删除这些文件。",
            "hint", wrap=True))
        v.addWidget(widgets.hline())

        self.legacy_warn = widgets.label("", "hint", wrap=True)
        v.addWidget(self.legacy_warn)

        v.addWidget(widgets.hline())
        v.addWidget(widgets.label("首次引导", "sectiontitle"))
        v.addWidget(widgets.label(
            "重新运行首次启动引导，可以按步骤检查或修改机器人、QQ 群、直播间与浏览器配置；"
            "也可以直接使用主界面的对应页面修改。", "hint", wrap=True))
        b4 = widgets.button("重新运行首次引导…")
        b4.clicked.connect(lambda: self.win.start_onboarding(force=True))
        v.addWidget(b4, 0, Qt.AlignLeft)
        v.addStretch(1)
        return w

    def refresh(self):
        s = self.store.config.get("settings", {})
        dyn = s.get("dynamics", {})
        def set_spin(sp, key, default):
            try:
                sp.setValue(int(dyn.get(key, default) if sp in (self.max_images_spin, self.max_per_cycle_spin,
                                                                self.feed_retries_spin, self.backoff_spin) else s.get(key, default)))
            except Exception:
                pass
        try:
            self.poll_spin.setValue(int(s.get("poll_interval", 10)))
            self.dyn_poll_spin.setValue(int(s.get("dynamic_poll_interval", 60)))
            self.start_min_cb.setChecked(bool(s.get("start_minimized", True)))
            self.min_tray_cb.setChecked(bool(s.get("minimize_to_tray", True)))
            self.autostart_cb.setChecked(scheduler.is_autostart_enabled())
            self.close_default.setChecked(s.get("notify_close", True))
            self.send_cover_cb.setChecked(bool(s.get("send_cover", True)))
            self.combine_cb.setChecked(bool(s.get("combine_media_text", True)))
            self.screenshot_cb.setChecked(bool(dyn.get("screenshot", True)))
            self.skip_live_cb.setChecked(bool(dyn.get("skip_live_rcmd", True)))
            at_all = s.get("at_all") or {}
            self.at_open_cb.setChecked(bool(at_all.get("open", False)))
            self.at_dynamic_cb.setChecked(bool(at_all.get("dynamic", False)))
            self.at_video_cb.setChecked(bool(at_all.get("video", False)))
            self.max_images_spin.setValue(int(dyn.get("max_images", 4)))
            self.max_per_cycle_spin.setValue(int(dyn.get("max_per_cycle", 5)))
            self.feed_retries_spin.setValue(int(dyn.get("feed_retries", 4)))
            self.retry_delay_spin.setValue(float(dyn.get("retry_delay", 2)))
            self.backoff_spin.setValue(int(dyn.get("backoff_on_412", 600)))
            self.login_panel.load(dyn)
            tpl = s.get("templates", {})
            self.open_edit.setPlainText(tpl.get("open") or "")
            self.close_edit.setPlainText(tpl.get("close") or "")
            self.dynamic_edit.setPlainText(tpl.get("dynamic") or "")
            self.video_edit.setPlainText(tpl.get("video") or "")
            self.browser_selector.set_value(s.get("browser") or {})
            self.browser_selector.ensure_detected()
            self.data_dir_label.setText(str(self.store.data_dir))
            lt = scheduler.legacy_task_state()
            if lt in ("running", "idle"):
                self.legacy_warn.setText("⚠ 检测到旧计划任务 QQBotBiliNotify 仍存在（状态：%s）。"
                                         "如果旧脚本仍在运行，会和新版同时推送，建议在「任务计划程序」中禁用它。" % lt)
            else:
                self.legacy_warn.setText("")
        except Exception as e:
            self.win.show_toast("读取设置失败：%s" % e)

    def _save(self):
        new_cfg = copy.deepcopy(self.store.config)
        s = new_cfg["settings"]
        dyn = s.setdefault("dynamics", {})
        s["poll_interval"] = int(self.poll_spin.value())
        s["dynamic_poll_interval"] = int(self.dyn_poll_spin.value())
        s["start_minimized"] = bool(self.start_min_cb.isChecked())
        s["minimize_to_tray"] = bool(self.min_tray_cb.isChecked())
        s["notify_close"] = self.close_default.isChecked()
        s["send_cover"] = bool(self.send_cover_cb.isChecked())
        s["combine_media_text"] = bool(self.combine_cb.isChecked())
        dyn["screenshot"] = bool(self.screenshot_cb.isChecked())
        dyn["skip_live_rcmd"] = bool(self.skip_live_cb.isChecked())
        dyn["max_images"] = int(self.max_images_spin.value())
        dyn["max_per_cycle"] = int(self.max_per_cycle_spin.value())
        dyn["feed_retries"] = int(self.feed_retries_spin.value())
        dyn["retry_delay"] = float(self.retry_delay_spin.value())
        dyn["backoff_on_412"] = int(self.backoff_spin.value())
        dyn["bili_cookie"] = self.login_panel.value()
        dyn.pop("_cookie_locked", None)
        s["at_all"] = {"open": bool(self.at_open_cb.isChecked()),
                       "dynamic": bool(self.at_dynamic_cb.isChecked()),
                       "video": bool(self.at_video_cb.isChecked())}
        s["templates"] = {"open": self.open_edit.toPlainText().strip(),
                          "close": self.close_edit.toPlainText().strip(),
                          "dynamic": self.dynamic_edit.toPlainText().strip(),
                          "video": self.video_edit.toPlainText().strip()}
        s["browser"] = self.browser_selector.value()
        bpath = s["browser"].get("path") or ""
        if bpath and not __import__("os").path.isfile(bpath):
            s["browser"] = {"provider": "", "path": ""}
            self.win.show_toast("原浏览器路径已失效，将自动检测可用浏览器。")
        errs = validate_config(new_cfg)
        if errs:
            widgets.warn(self, "设置未保存", "请修正以下问题：\n\n" + "\n".join("· " + e for e in errs))
            return
        want = bool(self.autostart_cb.isChecked())
        ok, msg = scheduler.set_autostart(want)
        if want and not ok:
            widgets.warn(self, "开机自启设置失败",
                         "无法写入开机启动项，其它设置仍会保存：\n%s" % msg)
            new_cfg["settings"]["autostart"] = False
        else:
            new_cfg["settings"]["autostart"] = want
        with self.store._lock:
            self.store.config = new_cfg
            self.store.save_config()
        self.win.on_config_changed()
        self.refresh()
        widgets.info(self, "保存成功", "设置已保存并生效；新的轮询间隔会立即应用。")


# ====================================================================== 帮助
class HelpPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.store = win.store
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        header = widgets.PageHeader("帮助与说明", "第一次使用、权限报错、模板变量与数据位置。")
        rerun = widgets.button("重新运行引导")
        rerun.clicked.connect(lambda: self.win.start_onboarding(force=True))
        header.add_action(rerun)
        opendir = widgets.button("打开数据目录")
        opendir.clicked.connect(lambda: widgets.open_path(str(self.store.data_dir)))
        header.add_action(opendir)
        v.addWidget(header)
        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(True)
        self.browser.setStyleSheet("QTextBrowser { background:#FFFFFF; border:1px solid #E4E8F0; border-radius:10px; padding:14px; }")
        v.addWidget(self.browser, 1)

    def refresh(self):
        self.browser.setHtml("""
        <style>
          body { font-family:"Microsoft YaHei UI"; color:#26364D; font-size:13px; line-height:150%%; }
          h2 { color:#1B2C49; font-size:16px; margin-top:16px; }
          h3 { color:#1B2C49; font-size:14px; margin-top:12px; }
          code { background:#F2F5FA; padding:1px 4px; border-radius:3px; }
          li { margin:4px 0; }
        </style>
        <h2>1. 快速开始</h2>
        <ol>
          <li><b>机器人：</b>在「机器人」页点「添加机器人…」，填入 QQ 开放平台（q.qq.com）机器人的 AppID 与 AppSecret，验证成功后保存。可以添加多个机器人，每个机器人可属于不同主 QQ 号；主 QQ 号只是本机备注，用于区分。</li>
          <li><b>个人：</b>在「接收对象」点「绑定个人或群」，让对方私聊机器人后勾选对应消息。点击「测试主动推送」检查权限。直播间取消「全部已启用群」后可混选个人和群。个人不会收到 @全体。</li>
          <li><b>拉群：</b>在「接收对象」页点「复制当前机器人邀请链接」，把机器人拉进目标 QQ 群。群主必须在「群设置 → 聊天信息 → 群机器人 → 对应机器人 → 管理」中打开「机器人主动在群聊内发言」。</li>
          <li><b>捕获群：</b>点「绑定个人或群…」，然后在 QQ 群里 @机器人 发送任意文字（例如「测试」），窗口会列出 group_openid，勾选后确定。QQ 官方接口使用 group_openid，而不是群号。</li>
          <li><b>直播间：</b>在「直播间」页点「添加直播间…」，填 B 站直播间号（URL live.bilibili.com/ 后的数字），点「查询直播间」自动得到 UP 名、UID、直播标题与动态 UID。选择负责机器人、接收对象与通知类型后保存。</li>
          <li><b>浏览器：</b>「设置 → 浏览器」会自动检测 Chrome / Edge / Firefox，点「测试截图」验证。没有浏览器时动态会降级为原图/文字，开播通知不受影响。</li>
        </ol>
        <h2>2. 多机器人与多直播间</h2>
        <p>每个直播间只由所选「负责机器人」发送，且只能选择该机器人绑定的群；「全部群」会跟随该机器人当前启用的群。一个机器人可以负责多个直播间；多个机器人互不影响，各自的 token 独立刷新。不同主 QQ 号下的机器人可以并存，请在「机器人」页用主 QQ（备注）与显示名称区分。</p>
        <h2>3. 通知规则</h2>
        <ul>
          <li><b>开播/下播：</b>由直播轮询检测状态变化；每个直播间独立记录状态，不因重启误报。</li>
          <li><b>动态：</b>仅在直播间勾选「动态」时轮询；默认跳过 B 站开播后自动发布的直播动态（DYNAMIC_TYPE_LIVE_RCMD），不把它当普通动态推送。手动测试动态不受此限制。</li>
          <li><b>新视频：</b>B 站投稿后生成的动态（DYNAMIC_TYPE_AV / 主体 ARCHIVE）在直播间勾选「新视频」时使用独立模板提醒；关闭「新视频」只会跳过这类投稿视频动态，普通动态不受影响。</li>
          <li><b>@全体成员：</b>设置页可分别打开开播、动态、新视频的全局默认开关，每个直播间可用「跟随全局 / 开启 / 关闭」单独覆盖。机器人必须是群管理员，且同一机器人同一群每个自然日（UTC+8）只能 @全体 一次。@全体 仅在 Markdown 消息中生效，程序会把图片放在前、<code>&lt;qqbot-at-everyone /&gt;</code> 放在文案前；发送失败会降级为不带 @ 的普通通知。下播提醒不使用 @全体。</li>
          <li><b>图文合并：</b>默认把封面/卡片图放在前、文案放在后，作为一条 QQ <b>Markdown</b> 消息发送（<code>msg_type=2</code>）；QQ 的 <code>msg_type=7</code> 富媒体消息不会显示 content 文案，所以不能用于图文合并。发送失败会降级为不带 @ 的普通图文（同一条 Markdown），仍失败再发纯文字；可在「设置 → 通知与模板」关闭合并。</li>
          <li><b>重试与补发：</b>QQ 接口遇到网络/DNS 等瞬时错误会自动重试；开播/下播发送部分失败时，只对失败的群补发（不重复打扰成功的群），保留 5 分钟；动态不补发。</li>
          <li><b>动态基线：</b>新添加的直播间不会补发历史动态；可到「直播间 → 编辑」点「重建动态基线」。正在直播的直播间初始可能显示「待检测」，属正常现象。</li>
        </ul>
        <h2>4. 模板占位符</h2>
        <p>开播：<code>{name}</code> <code>{title}</code> <code>{room_id}</code>；下播：<code>{name}</code> <code>{duration}</code>；动态：<code>{name}</code> <code>{action}</code> <code>{link}</code> <code>{id}</code> <code>{title}</code> <code>{text}</code>；新视频：<code>{name}</code> <code>{action}</code> <code>{link}</code> <code>{id}</code> <code>{title}</code> <code>{text}</code> <code>{jump_url}</code>。用 **{title}** 加粗标题，或用 **文字** 加粗固定内容。保存时会检查占位符。</p>
        <h2>5. 常见问题</h2>
        <h3>发送返回 40034105「主动消息失败, 无权限」</h3>
        <p>群主没有打开该机器人的群主动发言开关。打开后重试；被动回复不受此开关影响。官方机器人主动消息还存在账号/平台的频次限制，请避免频繁触发测试。</p>
        <h3>动态接口 412 或为空</h3>
        <p>B 站动态接口对未登录请求偶发限流；程序会重试，并在 412 后退避。可在「设置 → 常规」扫码登录或填写 B 站 Cookie 降低概率，或稍后再试。</p>
        <h3>动态没有卡片图</h3>
        <p>检查「设置 → 浏览器」是否检测到浏览器并按「测试截图」。浏览器失败会自动降级；也可查看「运行日志」。</p>
        <h3>@全体成员 没有生效</h3>
        <p>QQ 官方要求机器人是目标群的管理员，并且同一机器人同一群每个自然日只能 @全体 一次；当天用过会降级为普通通知。请检查「设置 → 通知与模板」的全局开关，以及直播间编辑里的覆盖选项，并查看运行日志或 state.json 的 at_all_usage。</p>
        <h3>旧版任务仍在推送</h3>
        <p>旧版脚本使用 Windows 计划任务 <code>QQBotBiliNotify</code>。若仍存在，请在「任务计划程序」中禁用，避免与新版重复发送。</p>
        <h2>6. 数据、安全与便携</h2>
        <p>数据目录：<code>%s</code>。<code>config.json</code> 保存机器人、群、直播间与设置；<code>state.json</code> 保存状态、动态基线、待补发队列与 @全体 每日额度；<code>app.log</code> 为运行日志。AppSecret 使用 Windows DPAPI 加密，仅当前 Windows 用户可解密，不会上传到任何服务器；但请不要把数据目录直接发给别人。</p>
        <h2>7. 浏览器支持</h2>
        <p>动态卡片截图支持 Chrome、Edge（Chromium 内核），以及 Firefox（新版支持 <code>--screenshot</code> 无头截图）。优先 Chrome → Edge → Firefox；Firefox 对窄窗口截图兼容性可能略差，若测试不理想可安装 Chrome/Edge 或手动指定其路径。</p>
        """ % str(self.store.data_dir).replace("\\", "\\\\"))
