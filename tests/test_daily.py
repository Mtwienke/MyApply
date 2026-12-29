import os
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from myapply.discovery import daily


class DailyConfigTests(unittest.TestCase):
    def test_timer_uses_workspace_configuration(self):
        examples = Path(__file__).resolve().parents[1] / "examples"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / ".private/discovery"
            directory.mkdir(parents=True)
            shutil.copy(examples / "search.yaml", root / "search.yaml")
            shutil.copy(examples / "profile.yaml", root / "candidate.yaml")
            (directory / "daily.yaml").write_text(
                "search: search.yaml\ncandidate: candidate.yaml\ntimezone: UTC\n"
                "start_hour: 12\nconnectivity_url: https://example.org/online\n"
            )
            with (
                patch.object(Path, "cwd", return_value=root),
                patch.dict(os.environ, MYAPPLY_TOKEN="test"),
                patch.object(daily.uvicorn, "run") as serve,
            ):
                daily.main()
            with (
                TestClient(serve.call_args.args[0], headers={"Authorization": "Bearer test"}) as client,
                patch.object(daily, "datetime") as clock,
                patch.object(daily, "online", return_value=False) as probe,
            ):
                clock.now.return_value = datetime(2026, 12, 24, 11)
                self.assertEqual(client.post("/shortlist/daily").json(), {"status": "not_due"})
                probe.assert_not_called()
                clock.now.return_value = datetime(2026, 12, 24, 12)
                self.assertEqual(client.post("/shortlist/daily").json(), {"status": "waiting_for_google"})
                clock.now.assert_called_with(ZoneInfo("UTC"))
                probe.assert_called_once_with("https://example.org/online")
