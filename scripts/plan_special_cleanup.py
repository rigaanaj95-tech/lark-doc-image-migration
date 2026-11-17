#!/usr/bin/env python3
"""Strip hyperlinks, @person, @doc from target doc blocks.

Reads a doc XML dump (--tgt) and outputs a plan (--out) of block_replace jobs.
Handles p/td/th/li containers (li covers list items inside table cells).
Safe nesting: uses ET.toxml per-element so nested tags are preserved.

Usage:
  python3 plan_special_cleanup.py --tgt /tmp/tgt_with_ids.json --out /tmp/special_cleanup.json

Cleanup rules:
  <a href="...">inner</a>                  → inner  (preserves inner formatting like <b>)
  <cite type="user" user-name="X" ...>     → X      (preserves plain name)
  <cite type="doc" title="T" ...>          → T      (preserves plain doc title)

Output JSON shape:
  [{"block_id": "...", "tag": "p|td|th|li", "content": "<p>...</p>",
    "had_a": bool, "had_user": bool, "had_doc": bool, "leftover": []}, ...]

leftover should be empty after run — if not, some nested tag was missed.
"""
import json, re
import argparse
import xml.etree.ElementTree as ET

TARGET_TAGS = {"p", "td", "th", "li"}
SPECIAL_MARKERS = ("<a ", "<a>", 'type="user"', 'type="doc"')


def strip_a(text):
    return re.sub(r'<a\b[^>]*>(.*?)</a>', r'\1', text, flags=re.S)


def strip_cite_user(text):
    def repl(m):
        n = re.search(r'user-name="([^"]*)"', m.group(0))
        return n.group(1) if n else ""
    return re.sub(r'<cite\b[^>]*type="user"[^>]*/?>(?:</cite>)?', repl, text)


def strip_cite_doc(text):
    def repl(m):
        n = re.search(r'title="([^"]*)"', m.group(0))
        return n.group(1) if n else ""
    return re.sub(r'<cite\b[^>]*type="doc"[^>]*/?>(?:</cite>)?', repl, text)


def clean(text):
    return strip_cite_doc(strip_cite_user(strip_a(text)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tgt", required=True, help="target doc JSON from docs +fetch --detail with-ids")
    ap.add_argument("--out", required=True, help="output plan JSON path")
    args = ap.parse_args()

    doc = json.load(open(args.tgt, encoding="utf-8"))
    root = ET.fromstring("<root>" + doc["data"]["document"]["content"] + "</root>")

    # collect blocks that need cleanup
    elements = []
    for el in root.iter():
        if el.tag not in TARGET_TAGS or not el.get("id"):
            continue
        raw = ET.tostring(el, encoding="unicode")
        if any(m in raw for m in SPECIAL_MARKERS):
            elements.append(el)

    print(f"plan_special_cleanup: {len(elements)} blocks need cleanup")

    jobs = []
    for el in elements:
        tag = el.tag
        bid = el.get("id")
        raw = ET.tostring(el, encoding="unicode")
        open_tag = re.match(r"<" + tag + r"\b([^>]*)>", raw).group(1)
        open_tag_no_id = re.sub(r'\s*id="[^"]*"', "", open_tag)
        inner = raw[raw.index(">") + 1:raw.rindex(f"</{tag}>")]
        new_inner = clean(inner)
        leftover = re.findall(r'(<a\b|<cite\b[^>]*type="(?:user|doc)")', new_inner)
        jobs.append({
            "block_id": bid,
            "tag": tag,
            "content": f"<{tag}{open_tag_no_id}>{new_inner}</{tag}>",
            "had_a": "<a " in raw or "<a>" in raw,
            "had_user": 'type="user"' in raw,
            "had_doc": 'type="doc"' in raw,
            "leftover": leftover,
        })

    json.dump(jobs, open(args.out, "w"), ensure_ascii=False, indent=2)

    tags = {}
    for j in jobs:
        tags[j["tag"]] = tags.get(j["tag"], 0) + 1
    leftover_total = sum(len(j["leftover"]) for j in jobs)
    print(f"  by container: {tags}")
    print(f"  <a>: {sum(1 for j in jobs if j['had_a'])}")
    print(f"  cite user: {sum(1 for j in jobs if j['had_user'])}")
    print(f"  cite doc: {sum(1 for j in jobs if j['had_doc'])}")
    print(f"  leftover after clean: {leftover_total}", "✓" if leftover_total == 0 else "⚠️ need manual fix")


if __name__ == "__main__":
    main()
