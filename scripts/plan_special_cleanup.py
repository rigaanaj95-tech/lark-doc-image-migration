#!/usr/bin/env python3
"""Plan disjoint replacements for links, user mentions and document mentions."""
import argparse
import copy
import xml.etree.ElementTree as ET

from doc_model import MEDIA_TAGS, inline_text, parse, read_document, special_tag
from migration_state import bind_plan, write_json
from plan_media_inserts import strip_ids

TARGET_TAGS = {"p", "td", "th", "li", "title", *(f"h{n}" for n in range(1, 10))}
RESOURCE_TAGS = {*MEDIA_TAGS, "source", "whiteboard", "sheet", "bitable", "task",
                 "synced_reference", "synced_source"}


def clean(el):
    """Unwrap links while preserving children and text on both sides."""
    for child in list(el):
        clean(child)
    for child in reversed(list(el)):
        if not special_tag(child):
            continue
        index = list(el).index(child)
        previous = el[index - 1] if index else None
        text = inline_text(child) if child.tag == "cite" else child.text or ""
        children = list(child) if child.tag == "a" else []
        if not children:
            text += child.tail or ""
        if previous is None:
            el.text = (el.text or "") + text
        else:
            previous.tail = (previous.tail or "") + text
        el.remove(child)
        for offset, item in enumerate(children):
            el.insert(index + offset, item)
        if children:
            children[-1].tail = (children[-1].tail or "") + (child.tail or "")


def build_plan(root):
    parents = {child: el for el in root.iter() for child in el}
    chosen = set()
    for el in root.iter():
        if not special_tag(el):
            continue
        current = parents[el]
        while current.tag not in TARGET_TAGS or not current.get("id"):
            current = parents.get(current)
            if current is None:
                raise ValueError("special tag has no supported block with an ID")
        chosen.add(current)

    jobs = []
    for el in root.iter():
        if el not in chosen:
            continue
        ancestor = parents[el]
        while ancestor is not None and ancestor not in chosen:
            ancestor = parents.get(ancestor)
        if ancestor is not None:
            continue
        if any(child.tag in RESOURCE_TAGS for child in el.iter()):
            raise ValueError("special cleanup would replace a block containing existing resources")
        replacement = copy.deepcopy(el)
        strip_ids(replacement)
        clean(replacement)
        replacement.tail = None
        leftover = [child.tag for child in replacement.iter() if special_tag(child)]
        jobs.append({"block_id": el.get("id"), "tag": el.tag,
                     "content": ET.tostring(replacement, encoding="unicode"),
                     "leftover": leftover})
    return jobs


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tgt", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    target = read_document(args.tgt)
    try:
        jobs = build_plan(parse(target["content"]))
    except ValueError as exc:
        raise SystemExit(f"special cleanup planning failed: {exc}")
    if any(job["leftover"] for job in jobs):
        raise SystemExit("special cleanup plan contains unresolved tags")
    write_json(args.out, bind_plan({"replaces": jobs}, target))
    print(f"special cleanup replacements: {len(jobs)}")


if __name__ == "__main__":
    main()
