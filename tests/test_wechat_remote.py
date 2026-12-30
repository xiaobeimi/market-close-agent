import base64
import io
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from deploy import wechat_draft as server
from market_close_agent import tech_desk, wechat
from market_close_agent.workbench import Workbench


class RemoteDraftTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.desk = Workbench(self.root)
        self.account = dict(appid="wx0123456789abcdef", server="example.org")
        (self.root / "wechat-account.json").write_text(json.dumps(self.account))
        buf = io.BytesIO()
        Image.new("RGB", (120, 60), "blue").save(buf, "JPEG")
        self.photo = buf.getvalue()
        self.id = self.desk.save("workbench_item", dict(
            title="本期科技", body="案例\n[[图1]]\n[[图2]]",
            cover_data=base64.b64encode(self.photo).decode()))["id"]
        with self.desk.db.connect() as conn:
            conn.execute("INSERT INTO workbench_tech VALUES (?,?,?,?,?,?)",
                         (self.id, "2026-12-29-07", "话题", "https://example.org",
                          self.photo, self.photo))
        self.endpoints = []
        for target, attr, mock in (
            (server, "credentials", lambda appid: ("test-token", "stable")),
            (server, "call", self.call),
            (subprocess, "run", self.ssh),
        ):
            ctx = patch.object(target, attr, mock)
            ctx.start()
            self.addCleanup(ctx.stop)

    def ssh(self, command, input, **kwargs):
        self.assertEqual(command[-2], "root@example.org")
        self.assertTrue(command[-1].endswith("python3 -I wechat_draft.py"))
        self.assertNotIn(b"test-token", input)
        result = json.dumps(server.handle(json.loads(input))).encode()
        self.assertNotIn(b"test-token", result)
        return subprocess.CompletedProcess(command, 0, result, b"")

    def call(self, endpoint, token, document=None, photo=None):
        self.endpoints.append(endpoint)
        if endpoint == "draft/count":
            return {"total_count": 0}
        if endpoint == "media/uploadimg":
            return {"url": "https://example.org/img" + str(len(self.endpoints))}
        if endpoint == "material/add_material":
            return {"media_id": "cover"}
        if endpoint == "draft/add":
            self.article = document["articles"][0]
            return {"media_id": "draft"}
        if endpoint == "draft/get":
            return {"news_item": [self.article]}
        raise AssertionError(endpoint)

    def send(self):
        return wechat.deliver(self.desk.db, self.root, self.id, "2026-12-29", 0)

    def receipt(self):
        with self.desk.db.connect() as conn:
            return dict(conn.execute("SELECT * FROM workbench_delivery WHERE id=?",
                                     (self.id,)).fetchone())

    def test_check_and_single_verified_draft(self):
        self.assertTrue(wechat.info(self.root)["configured"])
        self.assertEqual(wechat.connect(self.root, ""), {"ok": True, "mode": "stable"})
        self.assertEqual(self.send()["media_id"], "draft")
        self.assertEqual(self.receipt()["status"], "已回查")
        self.assertNotIn("figure-", self.article["content"])
        self.assertIn("https://example.org/img2", self.article["content"])
        with self.assertRaises(ValueError):
            self.send()
        self.assertEqual(self.endpoints, ["draft/count", "media/uploadimg", "media/uploadimg",
                                         "material/add_material", "draft/add", "draft/get"])

    def test_connection_refusal_can_retry_but_lost_result_cannot(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 255, b"", b"Permission denied (publickey)")):
            with self.assertRaisesRegex(ValueError, "SSH"):
                self.send()
        self.assertEqual(self.receipt()["status"], "失败")
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 245)):
            with self.assertRaisesRegex(ValueError, "未重复提交"):
                self.send()
        self.assertEqual(self.receipt()["status"], "待核对")
        with self.assertRaises(ValueError):
            self.send()
        self.assertFalse(self.endpoints)

    def test_mismatched_readback_keeps_id_and_prevents_resubmission(self):
        def mismatch(endpoint, *args, **kwargs):
            if endpoint == "draft/get":
                self.article["content"] = "<p>不同</p>"
            return self.call(endpoint, *args, **kwargs)
        with patch.object(server, "call", mismatch):
            with self.assertRaisesRegex(ValueError, "图片不完整"):
                self.send()
        self.assertEqual(self.receipt()["media_id"], "draft")
        self.assertEqual(self.receipt()["status"], "待核对")
        with self.assertRaises(ValueError):
            self.send()
        self.assertEqual(self.endpoints.count("draft/add"), 1)

    def test_add_explicit_refusal_and_uncertain_response(self):
        def fail(endpoint, *args, **kwargs):
            if endpoint == "draft/add":
                raise error
            return self.call(endpoint, *args, **kwargs)
        with patch.object(server, "call", fail):
            for error, status in [(server.Refused("微信错误"), "失败"),
                                  (OSError("test-token"), "待核对")]:
                with self.assertRaises(ValueError):
                    self.send()
                self.assertEqual(self.receipt()["status"], status)
                self.assertNotIn("test-token", self.receipt()["error"])

    def test_unsupported_action(self):
        self.assertIn("error", server.handle({"action": "publish"}))
        self.assertFalse(self.endpoints)

    def test_schedule_keeps_preview_after_failure_then_skips_confirmed_item(self):
        slot = "2026-12-29-07"
        with patch.object(server, "credentials", side_effect=server.Refused("微信凭据失效")):
            result = tech_desk.run(self.root, "finish", slot)
        self.assertEqual(result["wechat"], "失败")
        self.assertTrue(Path(result["html"]).is_file())
        self.assertIn("微信凭据失效", result["error"])
        self.assertEqual(tech_desk.run(self.root, "retry", slot)["wechat"], "已回查")
        self.assertEqual(tech_desk.run(self.root, "finish", slot)["wechat"], "已回查")
        self.assertEqual(self.endpoints.count("draft/add"), 1)
