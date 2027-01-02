import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from types import SimpleNamespace

import test_core as base
from bilinotify.core import models, login, support
from bilinotify.core.storage import Store
from bilinotify.core.qq import QQClient, recipient_path


class ReleaseTests(unittest.TestCase):
    def test_close_matrix_and_pending(self):
        for default in (True, False):
            for override in (True, False, None):
                with self.subTest(default=default, override=override):
                    info = {"live_status": 0}
                    eng, client, _ = base.EngineTests().make_engine(lambda _: info)
                    cfg = eng.config
                    r = cfg["rooms"][0]
                    cfg["settings"]["notify_close"] = default
                    r.update(enable_live=False, enable_close=override)
                    for live in (0, 1, 0):
                        info["live_status"] = live
                        eng._poll_live(r, cfg)
                        self.assertEqual(eng.store.state["rooms"]["r1"]["live_status"], live)
                        if live:
                            self.assertFalse(client.calls)
                    enabled = default if override is None else override
                    self.assertEqual(len(client.calls), 2 if enabled else 0)
                    item = dict(group_id="g1", openid="OPEN1", bot_id="b1", kind="close")
                    self.assertEqual(eng._allowed(r, cfg, item), enabled)

    def test_old_rooms(self):
        cfg = base.make_cfg()
        cfg["rooms"][1]["enable_live"] = False
        models.normalize_config(cfg)
        self.assertEqual([models.close_enabled(cfg,r) for r in cfg["rooms"]], [True,False])
        self.assertIsNone(cfg["rooms"][0]["enable_close"])

    def test_c2c_send(self):
        client = Mock()
        client.next_seq.return_value = 1
        QQClient.send_text(client, "c2c:ABC", "test")
        path, method, body = client.api.call_args.args
        self.assertEqual(path, "/v2/users/ABC/messages")
        self.assertNotIn("msg_id", body)
        self.assertEqual(recipient_path("c2c:ABC","files"), "/v2/users/ABC/files")
        self.assertEqual(recipient_path("ABC","messages"), "/v2/groups/ABC/messages")

    def test_mixed_destinations(self):
        eng, client, _ = base.EngineTests().make_engine(lambda _: {})
        cfg = eng.config
        r = cfg["rooms"][0]
        cfg["groups"].append(dict(id="p1", bot_id="b1", openid="c2c:U", name="个人"))
        self.assertEqual(len(models.target_groups(cfg,r)),2)
        r.update(all_groups=False, group_ids=["p1","g3"])
        self.assertEqual([g["id"] for g in models.target_groups(cfg,r)],["p1"])
        r["group_ids"].append("g1")
        self.assertFalse(eng._claim_at_all("b1","c2c:U","open"))
        self.assertEqual(len(models.target_groups(cfg,r)),2)
        self.assertEqual(support.transfer_data(cfg)["config"]["groups"][-1]["openid"],"c2c:U")

    def test_cookie_upgrade(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/"config.json"
            cfg = models.default_config()
            cfg["settings"]["dynamics"]["bili_cookie"] = "SESSDATA=unit-test"
            p.write_text(json.dumps(cfg))
            store = Store(folder)
            store.save_config()
            for path in Path(folder).glob("config.json*"):
                self.assertNotIn("unit-test",path.read_text(encoding="utf8"))
            self.assertEqual(Store(folder).config["settings"]["dynamics"]["bili_cookie"],"SESSDATA=unit-test")
            self.assertNotIn("unit-test",json.dumps(support.transfer_data(store.config)))

    def test_qr(self):
        qr = login.QRLogin()
        qr.client.jar = [SimpleNamespace(name="SESSDATA",value="fake",domain=".bilibili.com")]
        for code in (86101,86090,86038,0):
            with patch.object(login,"request",return_value={"data":{"code":code}}), patch.object(login,"check",return_value=(True,"ok")):
                again, msg, raw = qr.poll(0)
                self.assertEqual(again,code in (86101,86090))
                self.assertEqual(bool(raw),code==0)
        with patch.object(login,"request",return_value={"data":{"code":0}}), patch.object(login,"check",return_value=(False,"failed")):
            self.assertFalse(qr.poll(0)[2])

    def test_private_rejection_does_not_block_group(self):
        info = {"live_status": 0}
        eng, client, _ = base.EngineTests().make_engine(lambda _: info)
        cfg = eng.config
        room = cfg["rooms"][0]
        cfg["groups"].insert(0, dict(id="p1", bot_id="b1", openid="c2c:U", name="个人"))
        room.update(all_groups=False, group_ids=["p1","g1"])
        send = client.send_text
        def deliver(oid, text):
            if oid.startswith("c2c:"):
                raise PermissionError("denied")
            return send(oid, text)
        client.send_text = deliver
        eng._poll_live(room, cfg)
        info["live_status"] = 1
        eng._poll_live(room, cfg)
        eng._poll_live(room, cfg)
        self.assertEqual([call[1] for call in client.calls], ["OPEN1"])

    def test_capture_person(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock
        from bilinotify.core.capture import GroupCapture
        seen = []
        def accept(event):
            seen.append(event)
            cap._stop.set()
        cap = GroupCapture("app", "fake", on_group=accept)
        ws = MagicMock()
        ws.send = AsyncMock()
        event = {"op":0, "t":"C2C_MESSAGE_CREATE",
                 "d":{"author":{"user_openid":"abc"}, "content":"bind", "id":"test"}}
        ws.recv = AsyncMock(side_effect=["{}", json.dumps(event)])
        conn = MagicMock()
        conn.__aenter__.return_value = ws
        with patch.object(cap,"_get_token",return_value="test"), patch(
                "bilinotify.core.capture.http_json",return_value={"url":"wss://test.invalid"}), patch(
                "websockets.connect",return_value=conn):
            asyncio.run(asyncio.wait_for(cap._main(),timeout=2))
        self.assertEqual(seen[0]["openid"], "c2c:abc")
        self.assertEqual(seen[0]["content"],"bind")
        self.assertEqual(ws.send.await_count,1)

    def test_login_expired(self):
        with patch.object(login,"request",return_value={"code":-101}):
            ok, message = login.check("SESSDATA=test")
            self.assertFalse(ok)
            self.assertIn("失效",message)

    def test_personal_only_close_only_dialog(self):
        from PySide6.QtWidgets import QApplication, QLineEdit
        from PySide6.QtCore import Qt
        from bilinotify.ui.dialogs import RoomDialog
        from bilinotify.ui.onboarding import OnboardingWizard
        from bilinotify.core.engine import NotificationEngine
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            store.config = base.make_cfg()
            store.config["groups"] = [dict(id="p1", name="个人", bot_id="b1", openid="c2c:person")]
            engine = NotificationEngine(store)
            wizard = OnboardingWizard(store, engine)
            self.assertTrue(wizard._validate_step(2))
            self.assertEqual(wizard.login_panel.edit.echoMode(), QLineEdit.Password)
            dialog = RoomDialog(store, engine, None, store.config["rooms"][0])
            dialog.all_groups.setChecked(False)
            self.assertEqual(dialog.group_list.item(0).checkState(), Qt.Unchecked)
            dialog.group_list.item(0).setCheckState(Qt.Checked)
            dialog.live_cb.setChecked(False)
            dialog.close_combo.setCurrentIndex(1)
            dialog._on_save()
            self.assertEqual(dialog.result(),1)
            cfg = Store(folder).config
            room = cfg["rooms"][0]
            self.assertTrue(room["enable_close"])
            self.assertFalse(room["enable_live"])
            self.assertEqual([g["id"] for g in models.target_groups(cfg,room)],["p1"])
            wizard.deleteLater()
            dialog.deleteLater()
            app.processEvents()

    def test_login_only_in_general(self):
        from PySide6.QtWidgets import QApplication, QLineEdit
        from bilinotify.ui.pages_settings import SettingsPage
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            page = SettingsPage(SimpleNamespace(store=Store(folder)))
            page.show()
            edit = page.cookie_edit
            self.assertEqual(edit.echoMode(), QLineEdit.Password)
            edit.setText("SESSDATA=example")
            page.login_panel.status.setText("验证结果")
            for i in (0, 1, 3, 0, 1):
                page.tabs.setCurrentIndex(i)
                app.processEvents()
                self.assertFalse(page.tabs.widget(1).isAncestorOf(edit))
                self.assertEqual(edit.isVisible(), i == 0)
                if i == 0:
                    self.assertTrue(page.tabs.currentWidget().isAncestorOf(edit))
                    self.assertTrue(edit.isVisible())
                    self.assertEqual(page.login_panel.value(), "SESSDATA=example")
                    self.assertEqual(page.login_panel.status.text(), "验证结果")
            edit.clear()
            page.tabs.setCurrentIndex(0)
            self.assertFalse(page.login_panel.value())
            page.close()
            page.deleteLater()

    def test_template_reset_and_shared_risk_hint(self):
        from PySide6.QtWidgets import QApplication, QLabel, QPushButton
        from bilinotify.ui.pages_settings import SettingsPage
        from bilinotify.ui.onboarding import OnboardingWizard
        from bilinotify.core.engine import NotificationEngine
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            store.config["settings"]["templates"]["open"] = "custom"
            page = SettingsPage(SimpleNamespace(store=store, show_toast=Mock()))
            page.refresh()
            wizard = OnboardingWizard(store, NotificationEngine(store))
            def risk(panel):
                return next(w.text() for w in panel.findChildren(QLabel) if "412" in w.text())
            self.assertEqual(risk(wizard.login_panel), risk(page.login_panel))
            button = next(b for b in page.findChildren(QPushButton) if b.text() == "初始化模板")
            editors = {k: getattr(page, k + "_edit") for k in models.DEFAULT_TEMPLATES}
            for editor in editors.values():
                editor.setPlainText("edited")
            page.poll_spin.setValue(42)
            from PySide6.QtWidgets import QMessageBox
            choices = iter([QMessageBox.No, QMessageBox.Yes])
            def choose(dialog):
                self.assertEqual(dialog.defaultButton().text(), "否")
                self.assertEqual(dialog.escapeButton().text(), "否")
                self.assertEqual(dialog.button(QMessageBox.Yes).text(), "是")
                return next(choices)
            with patch.object(QMessageBox, "exec", choose):
                button.click()
                self.assertTrue(all(e.toPlainText() == "edited" for e in editors.values()))
                button.click()
            self.assertEqual({k:e.toPlainText() for k,e in editors.items()}, models.DEFAULT_TEMPLATES)
            self.assertEqual(page.poll_spin.value(),42)
            self.assertEqual(store.config["settings"]["templates"]["open"], "custom")
            self.assertFalse(store.config_path.exists())
            wizard.deleteLater()
            page.deleteLater()
            app.processEvents()
