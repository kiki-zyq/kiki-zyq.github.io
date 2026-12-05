import argparse
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlparse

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


def fetch_author(author_id):
    from scholarly import ProxyGenerator, scholarly

    def stop_at_captcha(*args, **kwargs):
        raise RuntimeError("CAPTCHA encountered; unattended refresh cannot continue")

    # Never launch an interactive browser in a scheduled job.
    ProxyGenerator._get_webdriver = stop_at_captcha
    scholarly.set_timeout(15)
    scholarly.set_retries(1)
    author = scholarly.search_author_id(author_id)
    scholarly.fill(author, sections=["basics", "indices", "counts", "publications"])
    return author


def fetch_in_process(author_id):
    try:
        process = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--worker", author_id],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
    except subprocess.TimeoutExpired as error:
        details = error.stderr or ""
        if isinstance(details, bytes):
            details = details.decode("utf-8", errors="replace")
        raise RuntimeError("Scholar request exceeded the 60-second deadline\n" + details[-2000:]) from error
    if process.returncode:
        raise RuntimeError(process.stderr.strip() or "Scholar worker failed")
    return json.loads(process.stdout)


def refresh(root=ROOT, attempts=3, retry_delay=20):
    author_id, required_ids = read_settings(root)
    destination = root / "_data/scholar.json"
    for attempt in range(1, attempts + 1):
        try:
            payload = normalize_author(fetch_in_process(author_id), author_id, required_ids)
        except Exception as error:
            print(f"Attempt {attempt}/{attempts}: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            if attempt < attempts:
                time.sleep(retry_delay)
                continue
            print("Refresh failed. The previous citation data has been preserved.", file=sys.stderr)
            return 1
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
    return 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker")
    parser.add_argument("--attempts", type=int, choices=range(1, 4), default=3)
    args = parser.parse_args()
    if args.worker:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
        try:
            print(json.dumps(fetch_author(args.worker), ensure_ascii=False))
            return 0
        except Exception as error:
            print(f"{type(error).__name__}: {error}", file=sys.stderr)
            return 1
    return refresh(attempts=args.attempts)


if __name__ == "__main__":
    sys.exit(main())
