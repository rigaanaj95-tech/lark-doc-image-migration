#!/usr/bin/env python3
"""Fetch valid DocxXML and optionally require two identical consecutive snapshots."""
import argparse
import subprocess
import time
import xml.etree.ElementTree as ET

from doc_model import parse
from migration_state import cli_env, cli_payload, error_category, write_json

RATE_LIMIT_BACKOFF = (15, 30, 45, 60, 90, 90, 120, 120)


def fetch_once(doc, detail, identity, brand):
    cmd = ["lark-cli", "docs", "+fetch", "--doc", doc,
           "--detail", detail, "--as", identity]
    try:
        process = subprocess.run(cmd, capture_output=True, text=True, env=cli_env(brand), timeout=120)
    except subprocess.TimeoutExpired:
        return None, "transient", "fetch timed out"
    except OSError as exc:
        return None, "parameter", str(exc)
    data, output = cli_payload(process)
    if process.returncode or data.get("ok") is not True:
        return None, error_category(data, "" if data else output), output[:220]
    document = (data.get("data") or {}).get("document") or {}
    content = document.get("content")
    if not document.get("document_id") or not isinstance(content, str) or not content.strip():
        return None, "validation", "missing document ID or content"
    try:
        root = parse(content)
    except ET.ParseError as exc:
        return None, "validation", f"XML parse failed: {exc}"
    return data, "ok", len(list(root.iter("table")))


def stable_key(data):
    document = data["data"]["document"]
    return tuple(document.get(key) for key in ("document_id", "revision_id", "content"))


def fetch(doc, detail="full", identity="user", brand="feishu", *, stable=False,
          retries=6, interval=5.0, expect_tables=None, expect_keyword=None):
    problem = "no attempts"
    for attempt in range(retries):
        data, category, info = fetch_once(doc, detail, identity, brand)
        if data is not None and stable:
            time.sleep(interval / 2)
            latest, category, detail_or_count = fetch_once(doc, detail, identity, brand)
            if latest is None:
                data, info = None, detail_or_count
            elif stable_key(data) != stable_key(latest):
                data, category, info = None, "validation", "consecutive document snapshots differ"
            else:
                data, info = latest, detail_or_count
        if data is not None:
            if expect_tables is not None and expect_tables != info:
                category, info = "validation", f"tables={info} expected={expect_tables}"
            elif expect_keyword and expect_keyword not in stable_key(data)[-1]:
                category, info = "validation", f"keyword {expect_keyword!r} missing"
            else:
                return data
        problem = f"{category}: {info}"
        print(f"[fetch {attempt + 1}/{retries}] {problem}", flush=True)
        if category in ("permission", "parameter") or attempt + 1 == retries:
            break
        wait = (RATE_LIMIT_BACKOFF[min(attempt, len(RATE_LIMIT_BACKOFF) - 1)]
                if category == "rate_limit" else interval * (attempt + 1))
        time.sleep(wait)
    raise SystemExit(f"FETCH FAILED: {problem}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--detail", default="full")
    parser.add_argument("--brand", default="feishu", choices=["lark", "feishu"])
    parser.add_argument("--as", dest="identity", default="user")
    parser.add_argument("--expect-tables", type=int)
    parser.add_argument("--expect-keyword")
    parser.add_argument("--stable", action="store_true")
    parser.add_argument("--retries", type=int, default=6)
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args()
    if args.retries < 1 or args.interval < 0:
        parser.error("retries must be positive and interval non-negative")
    data = fetch(args.doc, args.detail, args.identity, args.brand,
                 stable=args.stable, retries=args.retries, interval=args.interval,
                 expect_tables=args.expect_tables, expect_keyword=args.expect_keyword)
    write_json(args.out, data)
    print(f"[fetch ok] {args.out}", flush=True)


if __name__ == "__main__":
    main()
