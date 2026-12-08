import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import update_scholar as updater


AUTHOR = {
    "scholar_id": "author",
    "name": "Example Author",
    "citedby": 0,
    "hindex": 0,
    "i10index": 0,
    "publications": [{"author_pub_id": "author:paper", "bib": {"title": "Example Paper"}, "num_citations": 0}],
}


def profile(count="0"):
    cells = "".join('<td class="gsc_rsb_std">0</td>' for _ in range(6))
    return (
        '<div id="gsc_prf_in">Example Author</div>'
        f'<table id="gsc_rsb_st"><tr>{cells}</tr></table>'
        '<tr class="gsc_a_tr"><td><a class="gsc_a_at" '
        'href="/citations?citation_for_view=author%3Apaper">Example Paper</a></td>'
        f'<td><a class="gsc_a_ac gs_ibl">{count}</a><a class="gsc_a_am">*</a></td></tr>'
    )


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

    def check_refresh(self, fetch_result=None, error=None, expected_calls=2):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "_data").mkdir()
            output = root / "_data/scholar.json"
            previous = b'{"previous": "known-good-snapshot"}\n'
            output.write_bytes(previous)
            with patch.object(updater, "read_settings", return_value=("author", {"author:paper"})), patch.object(
                updater, "fetch_author", return_value=fetch_result, side_effect=error
            ) as fetch:
                status = updater.refresh(root, attempts=2, retry_delay=0)
            if status:
                self.assertEqual(output.read_bytes(), previous)
                self.assertEqual(fetch.call_count, expected_calls)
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

    def test_blocked_request_stops_without_retrying_or_changing_cache(self):
        error = HTTPError("https://scholar.google.com", 403, "Forbidden", {}, None)
        self.assertEqual(self.check_refresh(error=error, expected_calls=1), 1)

    def test_parser_accepts_blank_and_comma_separated_counts(self):
        for text, expected in [("", 0), ("1,234", 1234)]:
            result = updater.parse_profile(profile(text), "author")
            self.assertEqual(result["publications"][0]["num_citations"], expected)
            self.assertEqual(result["publications"][0]["author_pub_id"], "author:paper")

    def test_parser_rejects_block_pages_missing_fields_and_wrong_author(self):
        for document in [
            "<html>CAPTCHA</html>", profile("N/A"),
            profile().replace('class="gsc_a_ac gs_ibl"', 'class="missing"'),
            profile().replace("author%3Apaper", "other%3Apaper"),
        ]:
            with self.subTest(document=document), self.assertRaises(ValueError):
                updater.parse_profile(document, "author")

    def test_single_http_request_with_timeout(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = profile().encode()
        with patch.object(updater, "urlopen", return_value=response) as request:
            self.assertEqual(updater.fetch_author("author")["name"], "Example Author")
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.kwargs["timeout"], 25)
        self.assertIn("user=author", request.call_args.args[0].full_url)


if __name__ == "__main__":
    unittest.main()
