import base64
import io
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from market_close_agent.publishing import import_sources
from market_close_agent.workbench import Workbench


class PublishingTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.workbench = Workbench(self.root)

    def save(self, **data):
        return self.workbench.save("workbench_item", data)["id"]

    def item(self, number):
        return next(i for i in self.workbench.state()["items"] if i["id"] == number)

    def test_upgrade_old_item_preserves_content_and_report_identity(self):
        state = self.root / "old"
        state.mkdir()
        with sqlite3.connect(state / "exchange.sqlite3") as conn:
            conn.execute(
                "CREATE TABLE workbench_item (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "title TEXT, col TEXT, status TEXT, plan_date TEXT, note TEXT)"
            )
            conn.execute(
                "INSERT INTO workbench_item VALUES(23, '原题', '收盘日报', '已发布',"
                " '2026-12-25', '工作台日报页签自动生成（旧）')"
            )
        self.workbench = Workbench(state)
        self.assertEqual(self.item(23)["title"], "原题")
        self.assertEqual(self.item(23)["report_date"], "2026-12-25")
        self.save(id=23, plan_date="2026-12-26", note="保留备注", body="手写内容")
        latest = {"trade_date": "2026-12-25", "html": "daily-2026-12-25.html"}
        self.workbench._sync_daily_pipeline_item(latest)
        row = self.item(23)
        self.assertEqual(row["plan_date"], "2026-12-26")
        self.assertEqual(row["body"], "手写内容")
        self.assertEqual(row["note"], "保留备注")
        self.assertEqual(row["status"], "已发布")
        self.assertEqual(len(self.workbench.state()["items"]), 1)

    def test_daily_preview_uses_current_files_and_exact_trade_date(self):
        directory = self.root / "reports"
        directory.mkdir()
        report = directory / "daily-2026-12-25.html"
        report.write_bytes(b"first")
        self.assertEqual(self.workbench.latest_daily_html("2026-12-25"), b"first")
        self.assertEqual(self.workbench.state()["daily"]["latest"]["trade_date"], "2026-12-25")
        report.unlink()
        (directory / "daily-2026-12-28.html").write_bytes(b"second")
        self.assertIsNone(self.workbench.latest_daily_html("2026-12-25"))
        self.assertEqual(self.workbench.latest_daily_html(), b"second")

    def test_pipeline_sync_separate_from_manual_items(self):
        self.save(title="手动", col="收盘日报", plan_date="2026-12-26")
        latest = {"trade_date": "2026-12-26", "html": "daily-2026-12-26.html"}
        self.workbench._sync_daily_pipeline_item(latest)
        self.workbench._sync_daily_pipeline_item(latest)
        rows = self.workbench.state()["items"]
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[-1]["report_date"], latest["trade_date"])
        self.assertEqual(rows[-2]["title"], "手动")

    def test_revision_and_local_publication(self):
        article = self.save(title=" 本地稿 ", body="## 正文", sources="测试来源", draft_saved=True)
        self.save(id=article, revision=0, status="已发布")
        with self.assertRaises(ValueError):
            self.save(id=article, revision=0, body="过期窗口")
        row = self.item(article)
        self.assertEqual(row["body"], "## 正文")
        self.assertEqual(row["sources"], "测试来源")
        self.assertEqual(row["draft_saved"], 1)
        self.assertEqual(row["published_on"], self.workbench.state()["today"])
        self.save(id=article, status="写作中")
        self.assertEqual(self.item(article)["published_on"], "")
        for fields in ({"title": " "}, {"plan_date": "2026-02-31"}, {"status": "错"}):
            with self.assertRaises(ValueError):
                self.save(id=article, **fields)
        self.assertEqual(self.item(article)["title"], "本地稿")

    def test_covers_and_cleanup(self):
        ids = []
        for fmt in ("JPEG", "PNG"):
            output = io.BytesIO()
            Image.new("RGB", (120, 60), "red").save(output, fmt)
            data = base64.b64encode(output.getvalue()).decode()
            ids.append(self.save(title=fmt, cover_data=data))
        self.assertEqual(self.item(ids[0])["cover"]["width"], 120)
        self.assertEqual(self.item(ids[0])["cover"]["fingerprint"],
                         self.item(ids[1])["cover"]["fingerprint"])
        with self.assertRaises(ValueError):
            self.save(id=ids[0], cover_data="bm90IGFuIGltYWdl", body="错误")
        self.assertEqual(self.item(ids[0])["body"], "")
        self.save(id=ids[0], cover_data="")
        self.workbench.delete("workbench_item", ids[1])
        with self.workbench.db.connect() as conn:
            self.assertFalse(conn.execute("SELECT * FROM workbench_cover").fetchall())

    def test_rss_import_deduplicates_and_rolls_back(self):
        entry = {"name": "标题", "location": "https://example.org/news", "note": "来源"}
        added = import_sources(self.workbench.db, [entry, entry], "2026-12-28")
        self.assertEqual(added["added"], 1)
        with self.assertRaises(ValueError):
            import_sources(self.workbench.db, [
                {**entry, "location": "https://example.org/2"},
                {**entry, "location": "javascript:alert(1)"},
            ], "2026-12-28")
        self.assertEqual(len(self.workbench.state()["assets"]), 1)

    def test_no_reseeding_after_user_clears_pipeline(self):
        for item in self.workbench.state()["items"]:
            self.workbench.delete("workbench_item", item["id"])
        self.assertEqual(Workbench(self.root).state()["items"], [])
