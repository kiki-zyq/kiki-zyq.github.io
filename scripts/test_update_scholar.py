import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import update_scholar as updater


AUTHOR = {
    "scholar_id": "author",
    "name": "Example Author",
    "citedby": 0,
    "hindex": 0,
    "i10index": 0,
    "publications": [{"author_pub_id": "author:paper", "bib": {"title": "Example Paper"}, "num_citations": 0}],
}


class ScholarRefreshTests(unittest.TestCase):
    def test_zero_citations_are_valid(self):
        result = updater.normalize_author(AUTHOR, "author", {"author:paper"})
        self.assertEqual(result["publications"]["author:paper"]["citations"], 0)

    def test_missing_or_invalid_counts_are_rejected(self):
        for count in (None, False, -1, "10"):
            with self.subTest(count=count):
                author = copy.deepcopy(AUTHOR)
                author["publications"][0]["num_citations"] = count
                with self.assertRaises(ValueError):
                    updater.normalize_author(author, "author", {"author:paper"})
        author = copy.deepcopy(AUTHOR)
        del author["publications"][0]["num_citations"]
        with self.assertRaises(KeyError):
            updater.normalize_author(author, "author", {"author:paper"})

    def test_wrong_author_or_missing_paper_is_rejected(self):
        with self.assertRaises(ValueError):
            updater.normalize_author(AUTHOR, "other-author", {"author:paper"})
        with self.assertRaises(ValueError):
            updater.normalize_author(AUTHOR, "author", {"author:missing"})

    def test_duplicate_publication_is_rejected(self):
        author = copy.deepcopy(AUTHOR)
        author["publications"].append(copy.deepcopy(author["publications"][0]))
        with self.assertRaises(ValueError):
            updater.normalize_author(author, "author", {"author:paper"})

    def check_refresh(self, fetch_result=None, error=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "_data").mkdir()
            output = root / "_data/scholar.json"
            previous = b'{"previous": "known-good-snapshot"}\n'
            output.write_bytes(previous)
            with patch.object(updater, "read_settings", return_value=("author", {"author:paper"})), patch.object(
                updater, "fetch_in_process", return_value=fetch_result, side_effect=error
            ) as fetch:
                status = updater.refresh(root, attempts=2, retry_delay=0)
            if status:
                self.assertEqual(output.read_bytes(), previous)
                self.assertEqual(fetch.call_count, 2)
            else:
                payload = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(payload["publications"]["author:paper"]["citations"], 0)
                self.assertIn("updated_at", payload)
            self.assertEqual(list((root / "_data").glob("*.tmp")), [])
            return status

    def test_network_failure_preserves_previous_snapshot(self):
        self.assertEqual(self.check_refresh(error=RuntimeError("network timeout")), 1)

    def test_incomplete_response_preserves_previous_snapshot(self):
        author = copy.deepcopy(AUTHOR)
        author["publications"] = []
        self.assertEqual(self.check_refresh(fetch_result=author), 1)

    def test_success_updates_snapshot(self):
        self.assertEqual(self.check_refresh(fetch_result=AUTHOR), 0)

    def test_worker_has_a_deadline(self):
        with patch.object(updater.subprocess, "run", side_effect=subprocess.TimeoutExpired("worker", 60)):
            with self.assertRaisesRegex(RuntimeError, "60-second deadline"):
                updater.fetch_in_process("author")


if __name__ == "__main__":
    unittest.main()
