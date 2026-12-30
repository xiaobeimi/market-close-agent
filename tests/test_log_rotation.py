import logging
import tempfile
import unittest
from pathlib import Path

from market_close_agent.logging_setup import (
    BACKUP_COUNT,
    LOG_FILENAME,
    MAX_BYTES,
    setup_workbench_logging,
)


class RotatingHandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self._root_handlers = list(logging.getLogger().handlers)
        self._root_level = logging.getLogger().level

    def tearDown(self):
        root = logging.getLogger()
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        for handler in self._root_handlers:
            root.addHandler(handler)
        root.setLevel(self._root_level)
        self.tmp.cleanup()

    def test_defaults_are_256mb_and_five_files_total(self):
        self.assertEqual(MAX_BYTES, 256 * 1024 * 1024)
        self.assertEqual(BACKUP_COUNT, 4)  # current + .1-.4 = 5

    def test_logs_go_to_workbench_log_under_state_logs(self):
        handler = setup_workbench_logging(self.dir)
        logging.getLogger("some.module").info("hello-marker")
        handler.flush()
        log_file = self.dir / "logs" / LOG_FILENAME
        self.assertIn("hello-marker", log_file.read_text(encoding="utf-8"))

    def test_rollover_keeps_at_most_five_files_and_keeps_writing(self):
        handler = setup_workbench_logging(
            self.dir, max_bytes=300, backup_count=4)
        logger = logging.getLogger("rollover.test")
        for round_no in range(40):
            logger.info("round-%02d %s", round_no, "x" * 60)
        handler.flush()
        names = sorted(p.name for p in (self.dir / "logs").iterdir())
        self.assertEqual(names, [
            "workbench.log",
            "workbench.log.1",
            "workbench.log.2",
            "workbench.log.3",
            "workbench.log.4",
        ])
        current = (self.dir / "logs" / "workbench.log").read_text(
            encoding="utf-8")
        self.assertIn("round-39", current)
        logger.info("after-rollover-marker")
        handler.flush()
        self.assertIn(
            "after-rollover-marker",
            (self.dir / "logs" / "workbench.log").read_text(
                encoding="utf-8"))

    def test_exception_traceback_is_logged(self):
        handler = setup_workbench_logging(self.dir)
        try:
            raise ValueError("boom-marker")
        except ValueError:
            logging.getLogger("exc.test").exception("failed")
        handler.flush()
        text = (self.dir / "logs" / "workbench.log").read_text(
            encoding="utf-8")
        self.assertIn("Traceback", text)
        self.assertIn("ValueError: boom-marker", text)


if __name__ == "__main__":
    unittest.main()
