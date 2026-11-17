#!/usr/bin/env python3
"""Validated lark-cli docs fetch with retry — never silently accept a truncated snapshot.

Why: lark-cli occasionally returns a 200 response whose content is truncated (missing
leading blocks/tables) or loses an earlier-inserted block server-side. Downstream
planners align media by table index, so a truncated snapshot causes wholesale
misalignment and expensive rework. This wrapper validates every fetch and retries
until the snapshot is complete.

Usage:
  python3 fetch_doc.py --doc <url_or_id> --out file.json [--detail full]
      [--brand lark|feishu] [--expect-tables N] [--expect-keyword 文本]
      [--stable] [--retries 6] [--interval 5]

Checks (all must pass):
  - response ok=true and content parses as XML
  - --expect-tables N   : table count equals N (structure-aligned docs share the count)
  - --expect-keyword K  : keyword present in content
  - --stable            : two consecutive fetches agree on table count and length
                          (length difference < 2%); catches truncation deterministically
Exit code 0 only when all requested checks pass.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET


def fetch_once(doc, detail, identity, brand):
    env = dict(os.environ)
    if brand == "lark":
        env["LARKSUITE_CLI_BRAND"] = "lark"
    cmd = ["lark-cli", "docs", "+fetch", "--doc", doc,
           "--detail", detail, "--as", identity]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    out = p.stdout or p.stderr
    try:
        data = json.loads(out)
    except Exception:
        return None, f"non-json output: {out[:160]}"
    if not data.get("ok"):
        err = data.get("error", {})
        return None, f"api error code={err.get('code')} {err.get('message', '')[:120]}"
    content = data.get("data", {}).get("document", {}).get("content", "")
    if not content:
        return None, "empty content"
    try:
        root = ET.fromstring("<root>" + content + "</root>")
    except ET.ParseError as e:
        return None, f"xml parse failed: {e}"
    return data, {
        "content": content,
        "length": len(content),
        "tables": len(list(root.iter("table"))),
        "images": len(list(root.iter("img"))),
        "figures": len(list(root.iter("figure"))),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--detail", default="full",
                    help="full already carries block ids on <p> blocks; use it for planning too")
    ap.add_argument("--brand", default="feishu", choices=["lark", "feishu"])
    ap.add_argument("--as", dest="identity", default="user")
    ap.add_argument("--expect-tables", type=int, default=None)
    ap.add_argument("--expect-keyword", default=None)
    ap.add_argument("--stable", action="store_true",
                    help="require two consecutive fetches to agree before accepting")
    ap.add_argument("--retries", type=int, default=6)
    ap.add_argument("--interval", type=float, default=5.0)
    args = ap.parse_args()

    last_err = ""
    for attempt in range(1, args.retries + 1):
        data, info = fetch_once(args.doc, args.detail, args.identity, args.brand)
        if data is None:
            last_err = info
            print(f"[fetch {attempt}/{args.retries}] {info}", flush=True)
            time.sleep(args.interval * attempt)
            continue

        problems = []
        if args.expect_tables is not None and info["tables"] != args.expect_tables:
            problems.append(f"tables={info['tables']} expected={args.expect_tables}")
        if args.expect_keyword and args.expect_keyword not in info["content"]:
            problems.append(f"keyword {args.expect_keyword!r} missing")
        if args.stable:
            time.sleep(max(1.0, args.interval / 2))
            data2, info2 = fetch_once(args.doc, args.detail, args.identity, args.brand)
            if data2 is None:
                problems.append(f"stability re-fetch failed: {info2}")
            elif info2["tables"] != info["tables"]:
                problems.append(f"unstable tables {info['tables']} vs {info2['tables']}")
            elif abs(info2["length"] - info["length"]) / max(info["length"], 1) > 0.02:
                problems.append(f"unstable length {info['length']} vs {info2['length']}")
            else:
                data, info = data2, info2  # keep the second validated snapshot

        if problems:
            last_err = "; ".join(problems)
            print(f"[fetch {attempt}/{args.retries}] validation failed: {last_err}", flush=True)
            time.sleep(args.interval * attempt)
            continue

        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        print(f"[fetch ok] {args.out} len={info['length']} tables={info['tables']} "
              f"img={info['images']} figure={info['figures']}", flush=True)
        return

    print(f"FETCH FAILED after {args.retries} attempts: {last_err}", file=sys.stderr)
    raise SystemExit(1)


if __name__ == "__main__":
    main()
