#!/usr/bin/env python3
"""Verify the target doc matches the source doc in media counts and container shape.

Media = images (<img>) and video/file attachments (<figure><source/></figure>).

Usage:
  python3 verify.py --src source.json --tgt target.json

Exits 0 when all checks pass, 1 otherwise. Checks:
  1. total image and figure counts
  2. per-table media counts
  3. per-leaf-container media counts and tag sequence
  4. no leading empty paragraph before a media block
  5. top-level media counts
  6. special tags zero (<a>, cite type="user", cite type="doc")
"""
import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET

MEDIA_TAGS = ("img", "figure")


def load_content(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["data"]["document"]["content"]


def parse(content):
    return ET.fromstring("<root>" + content + "</root>")


def leaf_containers(root):
    out = {}
    for ti, table in enumerate(root.iter("table")):
        for ri, tr in enumerate(table.iter("tr")):
            for ci, td in enumerate(list(tr.iter("td"))):
                grids = [c for c in td if c.tag == "grid"]
                if grids:
                    for gi, grid in enumerate(grids):
                        for coli, col in enumerate(grid):
                            out[f"t{ti}r{ri}c{ci}g{gi}col{coli}"] = col
                else:
                    out[f"t{ti}r{ri}c{ci}"] = td
    return out


def media_seq(container):
    return [c.tag for c in container if c.tag in MEDIA_TAGS]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--tgt", required=True)
    args = ap.parse_args()

    src = parse(load_content(args.src))
    tgt = parse(load_content(args.tgt))
    errors = []

    # 1. total image and figure counts
    s_img, t_img = len(list(src.iter("img"))), len(list(tgt.iter("img")))
    s_fig, t_fig = len(list(src.iter("figure"))), len(list(tgt.iter("figure")))
    if s_img != t_img:
        errors.append(f"total images differ: source={s_img} target={t_img}")
    if s_fig != t_fig:
        errors.append(f"total figures differ: source={s_fig} target={t_fig}")

    # 2. per-table media counts
    s_tables = [len([m for m in t.iter() if m.tag in MEDIA_TAGS]) for t in src.iter("table")]
    t_tables = [len([m for m in t.iter() if m.tag in MEDIA_TAGS]) for t in tgt.iter("table")]
    if s_tables != t_tables:
        errors.append("per-table media counts differ at: "
                      + str([(i + 1, a, b) for i, (a, b) in
                             enumerate(zip(s_tables, t_tables)) if a != b]))

    # 3. per-leaf-container media counts and tag sequence
    s_leaves, t_leaves = leaf_containers(src), leaf_containers(tgt)
    for key, cont in s_leaves.items():
        seq = media_seq(cont)
        if not seq:
            continue
        t_seq = media_seq(t_leaves.get(key, ET.Element("x")))
        if t_seq != seq:
            errors.append(f"container {key}: source={seq} target={t_seq}")

    # 4. no leading empty paragraph before media
    for key, cont in t_leaves.items():
        children = [c for c in cont]
        if not children or children[0].tag != "p":
            continue
        if any(c.tag in MEDIA_TAGS for c in children) and \
                "".join(children[0].itertext()).strip() == "":
            errors.append(f"container {key}: leading empty paragraph before media")

    # 5. top-level media counts
    s_top = sum(1 for c in src if c.tag in MEDIA_TAGS)
    t_top = sum(1 for c in tgt if c.tag in MEDIA_TAGS)
    if s_top != t_top:
        errors.append(f"top-level media differ: source={s_top} target={t_top}")

    # 6. special tags zero in target (stripped during cleanup step)
    tgt_raw = load_content(args.tgt)
    a_count = len(re.findall(r'<a\b', tgt_raw))
    user_count = len(re.findall(r'type="user"', tgt_raw))
    doc_count = len(re.findall(r'type="doc"', tgt_raw))
    if a_count:
        errors.append(f"target still has <a> tags: {a_count}")
    if user_count:
        errors.append(f"target still has cite type=user: {user_count}")
    if doc_count:
        errors.append(f"target still has cite type=doc: {doc_count}")

    print(f"total images:  source={s_img} target={t_img}")
    print(f"total figures: source={s_fig} target={t_fig}")
    print(f"tables: {len(s_tables)} matched={s_tables == t_tables}")
    print(f"top-level media: source={s_top} target={t_top}")
    print(f"special tags in target: <a>={a_count} cite_user={user_count} cite_doc={doc_count}")
    if errors:
        print("\nFAILED:")
        for e in errors[:30]:
            print("  -", e)
        sys.exit(1)
    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    main()
