"""Shared optional login controls for onboarding and settings."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap, QImage
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget
from ..core.login import QRLogin, check
from . import widgets
from .workers import run_async


class LoginPanel(QWidget):
    def __init__(self, store):
        super().__init__()
        self.store = store
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.edit = QLineEdit()
        self.edit.setEchoMode(QLineEdit.Password)
        self.edit.setPlaceholderText("可选 · 粘贴自己的 B 站 Cookie")
        self.edit.setClearButtonEnabled(True)
        row.addWidget(self.edit, 1)
        self.verify = widgets.button("验证")
        self.verify.clicked.connect(self.validate)
        for title, slot in (("扫码登录", self.scan), ("填写教程", self.help)):
            button = widgets.button(title)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addWidget(self.verify)
        layout.addLayout(row)
        self.status = widgets.label("", "hint", wrap=True)
        layout.addWidget(self.status)
        layout.addWidget(widgets.label(
            "扫码登录或填写有效的 B 站 Cookie，可能减少匿名访问引起的 412 风控报错。"
            "若仍出现 412，请等待程序自动重试。", "hint", wrap=True))
        self.edit.textChanged.connect(self.changed)
        self.load(store.config["settings"]["dynamics"])

    def load(self, dyn):
        self.edit.setText(dyn.get("bili_cookie") or "")
        self.changed()
        if dyn.get("_cookie_locked"):
            self.status.setText("当前账户无法解密旧 Cookie，请重新登录。")

    def changed(self):
        self.status.setText("点击验证检查登录状态。清空后保存即可退出。" if self.value()
                            else "未填写，可跳过。")

    def value(self):
        return self.edit.text().strip().removeprefix("Cookie:").strip()

    def uid(self):
        return next((r["dynamic_uid"] for r in self.store.config["rooms"] if r.get("dynamic_uid")), 0)

    def help(self):
        widgets.info(self, "手动填写 B 站 Cookie",
                     "1. 用自己的浏览器登录 www.bilibili.com，打开一个 UP 主的动态页。\n"
                     "2. 按 F12 → 网络（Network），刷新页面，搜索 feed/space。\n"
                     "3. 选择 api.bilibili.com 的动态请求，在标头 → 请求标头中找到 Cookie。\n"
                     "4. 只复制 Cookie 的值，粘贴后点验证，再点击下一步或保存设置。\n\n"
                     "登录凭证仅供本人使用，请勿分享、截图或发送给他人。保存后由当前 Windows 账户加密。"
                     "失效时重新登录即可。")

    def validate(self):
        raw, uid = self.value(), self.uid()
        if not raw:
            return self.changed()
        self.status.setText("正在检查登录和动态访问…")
        run_async(lambda: check(raw, uid),
                  lambda result: self.status.setText(result[1]) if raw == self.value() else None,
                  busy=self.verify)

    def scan(self):
        dialog = ScanDialog(self.uid(), self)
        if dialog.exec() == QDialog.Accepted:
            self.edit.setText(dialog.cookie)
            self.status.setText("已登录，动态读取正常。请点下一步或保存设置。")
        dialog.deleteLater()


class ScanDialog(QDialog):
    def __init__(self, uid, parent):
        super().__init__(parent)
        self.setWindowTitle("使用哔哩哔哩 App 扫码")
        self.uid = uid
        self.login = QRLogin()
        self.cookie = ""
        self.active = True
        layout = QVBoxLayout(self)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.image)
        self.msg = QLabel("正在请求 B 站登录二维码…")
        self.msg.setMinimumWidth(325)
        self.msg.setWordWrap(True)
        layout.addWidget(self.msg)
        cancel = widgets.button("关闭并返回手动填写")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(self.stop)
        run_async(self.login.generate, self.show_code, self.failed)

    def stop(self, *_):
        self.active = False
        self.timer.stop()

    def failed(self, *_):
        if self.active:
            self.msg.setText("扫码服务暂不可用，请改用手动填写。")
            self.image.clear()

    def show_code(self, url):
        if not self.active:
            return
        import qrcode
        qr = qrcode.QRCode(box_size=5, border=4)
        qr.add_data(url)
        img = qr.make_image().convert("RGB")
        pixels = img.tobytes()
        image = QImage(pixels, img.width, img.height, img.width * 3, QImage.Format_RGB888)
        self.image.setPixmap(QPixmap.fromImage(image))
        self.msg.setText("请用哔哩哔哩 App 扫码确认，仅在本机使用。")
        self.timer.start(2500)
        QTimer.singleShot(180000, self, self.expire)

    def expire(self):
        if self.active:
            self.timer.stop()
            self.image.clear()
            self.msg.setText("扫码已超时，请关闭后重试。")
            self.active = False

    def poll(self):
        run_async(lambda: self.login.poll(self.uid), self.update_result, self.failed)

    def update_result(self, result):
        if not self.active:
            return
        again, message, self.cookie = result
        self.msg.setText(message)
        if self.cookie:
            self.accept()
        elif again:
            self.timer.start(2500)
        else:
            self.image.clear()
