import io
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from market_close_agent import tech_article, tech_radar
from market_close_agent.workbench import Workbench
from deploy import wechat_draft, dot_art
from market_close_agent import tech_layout

with (
    patch.dict(
        sys.modules,
        tech_radar=tech_radar,
        wechat_draft=wechat_draft,
        dot_art=dot_art,
        tech_layout=tech_layout,
    ),
    patch.object(sys, "path", sys.path.copy()),
):
    from deploy import dot_editor as editor


class CloudEditorTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.slot = "2026-12-29-13"
        self.folder = self.root / self.slot
        self.folder.mkdir()
        (self.folder / "board.sent").touch()
        self.now = datetime(2026, 12, 29, 13, 5, tzinfo=tech_radar.ZONE)
        self.story = dict(
            title="原创标题",
            topic_url="https://example.com/a",
            sources=["https://example.com/a", "https://example.org/b"],
            reason="验证",
            cover="科技图文",
            body="正文" * 500 + "\n[[图1]]\n[[图2]]",
            figures=[
                [k, "时间|昨天", "起因|事件", "下一步|核实"] for k in ("事实", "决策")
            ],
        )
        img = io.BytesIO()
        Image.new("RGB", (200, 100), "navy").save(img, "JPEG")
        self.photo = img.getvalue()
        ctx = patch.multiple(
            editor,
            ARCHIVE=self.root,
            recent=lambda slot: [],
            artwork=lambda story, slot: [self.photo] * 3,
            fetch=lambda: "head",
            read_file=lambda head, path: json.dumps(self.story).encode(),
            push=lambda *args: None,
        )
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_slot_boundaries(self):
        for h, m, hour in [
            (6, 44, None),
            (6, 45, "07"),
            (10, 59, "07"),
            (12, 15, None),
            (13, 0, "13"),
            (18, 50, "19"),
            (22, 59, "19"),
            (23, 0, None),
        ]:
            slot, elapsed = editor.current(self.now.replace(hour=h, minute=m))
            self.assertEqual(slot and slot[-2:], hour)

    def test_readback_and_import_are_idempotent_even_if_push_fails(self):
        def fake(request):
            saved = request["content"].replace(
                'src="figure-', 'src="https://example.org/'
            )
            return dict(
                ok=True,
                media_id="my-draft",
                thumb="image",
                saved=dict(
                    title=request["title"], content=saved, thumb_media_id="image"
                ),
            )

        with patch.object(wechat_draft, "handle", side_effect=fake) as send:
            with patch.object(editor, "push", side_effect=OSError):
                with self.assertRaises(OSError):
                    editor.tick(self.now)
            editor.tick(self.now)
            editor.tick(self.now)
            send.assert_called_once()
        req = dict(action="sync", appid=editor.APPID, known=[])
        batch = editor.export(req)
        self.assertEqual(len(batch["articles"]), 1)
        self.assertNotIn("my-draft", json.dumps(batch))
        desk = Workbench(self.root / "desk")
        row = batch["articles"][0]
        self.assertEqual(tech_article.import_verified(desk.db, row), 1)
        self.assertEqual(tech_article.import_verified(desk.db, row), 0)
        synced = next(i for i in desk.state()["items"] if i.get("slot") == self.slot)
        self.assertEqual(synced["delivery"]["status"], "已回查")
        self.assertTrue(synced["draft_saved"])
        self.assertEqual(editor.export(dict(req, known=[self.slot]))["articles"], [])

    def test_lost_response_is_never_retried(self):
        with patch.object(
            wechat_draft, "handle", return_value={"uncertain": True}
        ) as send:
            editor.tick(self.now)
            editor.tick(self.now)
            send.assert_called_once()
        self.assertEqual(
            json.loads((self.folder / "receipt.json").read_text())["status"], "待核对"
        )

    def test_reject_duplicate_or_incomplete_story(self):
        with self.assertRaises(ValueError):
            editor.validate(self.story, [self.story])
        self.story["figures"].pop()
        with patch.object(wechat_draft, "handle") as send:
            editor.tick(self.now)
            send.assert_not_called()
        self.assertEqual(
            json.loads((self.folder / "receipt.json").read_text())["status"], "需修订"
        )
