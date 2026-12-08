import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
import yaml


ROOT = Path(__file__).resolve().parents[1]


def read_settings(root):
    config = yaml.safe_load((root / "_config.yml").read_text(encoding="utf-8"))
    author_id = parse_qs(urlparse(config["author"]["googlescholar"]).query)["user"][0]
    papers = yaml.safe_load((root / "_data/publications.yml").read_text(encoding="utf-8"))["papers"]
    required_ids = {
        paper["stats"]["scholar_id"]
        for paper in papers
        if paper.get("stats", {}).get("scholar_id")
    }
    if not required_ids or any(not key.startswith(author_id + ":") for key in required_ids):
        raise ValueError("Missing or mismatched Scholar publication IDs")
    return author_id, required_ids


def citation_count(value):
    if type(value) is not int or value < 0:
        raise ValueError(f"Invalid citation count: {value!r}")
    return value


def normalize_author(author, author_id, required_ids):
    if author.get("scholar_id") != author_id or not author.get("name"):
        raise ValueError("Unexpected or missing Scholar author")
    publications = {}
    for paper in author["publications"]:
        key = paper["author_pub_id"]
        if not key.startswith(author_id + ":") or key in publications:
            raise ValueError(f"Unexpected or duplicate publication ID: {key}")
        title = paper["bib"]["title"]
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"Missing title for {key}")
        publications[key] = {"title": title, "citations": citation_count(paper["num_citations"])}
    missing = required_ids - publications.keys()
    if missing:
        raise ValueError("Scholar response is missing publications: " + ", ".join(sorted(missing)))
    return {
        "scholar_id": author_id,
        "name": author["name"],
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_citations": citation_count(author["citedby"]),
        "h_index": citation_count(author["hindex"]),
        "i10_index": citation_count(author["i10index"]),
        "publications": dict(sorted(publications.items())),
    }


def parse_count(text, allow_empty=False):
    text = text.strip().replace(",", "")
    if not text and allow_empty:
        return 0
    if not text.isascii() or not text.isdecimal():
        raise ValueError(f"Unexpected Scholar count: {text!r}")
    return int(text)


def parse_profile(document, author_id):
    soup = BeautifulSoup(document, "html.parser")
    name = soup.select_one("#gsc_prf_in")
    rows = soup.select("tr.gsc_a_tr")
    indices = soup.select("#gsc_rsb_st td.gsc_rsb_std")
    if name is None or not rows or len(indices) != 6:
        raise ValueError("Incomplete Scholar profile (possibly a blocked request)")
    papers = []
    for row in rows:
        title = row.select_one("a.gsc_a_at")
        count = row.select_one("a.gsc_a_ac")
        if title is None or count is None:
            raise ValueError("Missing Scholar title or citation field")
        key = parse_qs(urlparse(title.get("href", "")).query).get("citation_for_view", [""])[0]
        if not key.startswith(author_id + ":"):
            raise ValueError("Scholar returned a different author's publication")
        papers.append({
            "author_pub_id": key,
            "bib": {"title": title.get_text(strip=True)},
            "num_citations": parse_count(count.get_text(strip=True), allow_empty=True),
        })
    return {
        "scholar_id": author_id,
        "name": name.get_text(strip=True),
        "citedby": parse_count(indices[0].get_text(strip=True)),
        "hindex": parse_count(indices[2].get_text(strip=True)),
        "i10index": parse_count(indices[4].get_text(strip=True)),
        "publications": papers,
    }


def fetch_author(author_id):
    url = "https://scholar.google.com/citations?" + urlencode({"user": author_id, "hl": "en", "pagesize": 100})
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; AcademicHomepage/1.0)"})
    with urlopen(request, timeout=25) as response:
        return parse_profile(response.read().decode("utf-8"), author_id)


def refresh(root=ROOT, attempts=3, retry_delay=20):
    author_id, required_ids = read_settings(root)
    destination = root / "_data/scholar.json"
    for attempt in range(1, attempts + 1):
        try:
            payload = normalize_author(fetch_author(author_id), author_id, required_ids)
        except Exception as error:
            print(f"Attempt {attempt}/{attempts}: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            if isinstance(error, HTTPError) and 400 <= error.code < 500:
                print("Access denied or rate-limited; waiting for the next scheduled run.", file=sys.stderr)
                break
            if attempt < attempts:
                time.sleep(retry_delay)
                continue
            break
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, suffix=".tmp", delete=False) as output:
            json.dump(payload, output, ensure_ascii=False, indent=2)
            output.write("\n")
            temporary = Path(output.name)
        try:
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        print(f"Updated {len(payload['publications'])} publications; total citations: {payload['total_citations']}.")
        return 0
    print("Refresh failed. The previous citation data and timestamp have been preserved.", file=sys.stderr)
    return 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempts", type=int, choices=range(1, 4), default=3)
    args = parser.parse_args()
    return refresh(attempts=args.attempts)


if __name__ == "__main__":
    sys.exit(main())
