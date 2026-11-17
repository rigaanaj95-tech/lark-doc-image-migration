#!/usr/bin/env python3
"""Build a cleanup plan that removes/moves leading empty paragraphs left before media.

Media = images (<img>) and video/file attachments (<figure><source/></figure>).

Usage:
  python3 plan_cleanup.py --src source.json --tgt target.json --out cleanup_plan.json

Background: inserting media with block_insert_after on an empty <p> anchor leaves the
empty paragraph before the media block, producing unwanted top whitespace. The source
doc defines the correct shape:
  - source container has NO trailing paragraph  -> delete the leading empty <p>
  - source container HAS a trailing <p>          -> move the leading <p> after the last
    media block
Only containers whose first child is an empty <p> followed by media are considered.
"""
import argparse
import json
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


def media_blocks(container):
    return [c for c in container if c.tag in MEDIA_TAGS]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--tgt", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    src_root = parse(load_content(args.src))
    tgt_root = parse(load_content(args.tgt))
    src_leaves = leaf_containers(src_root)
    tgt_leaves = leaf_containers(tgt_root)

    delete_tasks, move_tasks, problems = [], [], []

    for path, scont in src_leaves.items():
        if not media_blocks(scont):
            continue
        tcont = tgt_leaves.get(path)
        if tcont is None:
            problems.append({"path": path, "reason": "target container missing"})
            continue
        tch = [c for c in tcont]
        if not tch or tch[0].tag != "p":
            continue  # no leading paragraph, nothing to fix
        lead = tch[0]
        if "".join(lead.itertext()).strip() != "":
            problems.append({"path": path, "reason": "leading paragraph is not empty"})
            continue
        src_children = [c for c in scont]
        source_has_trailing_p = src_children[-1].tag == "p"
        if source_has_trailing_p:
            media = media_blocks(tcont)
            if not media:
                problems.append({"path": path, "reason": "no target media to move after"})
                continue
            move_tasks.append({
                "path": path,
                "p_id": lead.get("id"),
                "anchor_media": media[-1].get("id"),
            })
        else:
            delete_tasks.append({"path": path, "p_id": lead.get("id")})

    plan = {"delete": delete_tasks, "move": move_tasks, "problems": problems}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)

    print(f"delete tasks: {len(delete_tasks)}")
    print(f"move tasks:   {len(move_tasks)}")
    print(f"problems:     {len(problems)}")
    for p in problems:
        print("  PROBLEM", p)


if __name__ == "__main__":
    main()
