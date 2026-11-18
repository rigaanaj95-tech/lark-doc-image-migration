#!/usr/bin/env python3
"""Plan media runs after aligned blocks, including in table cells and columns."""
import argparse
import copy
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from doc_model import (containers, parse, read_document, media_error, media_sequence,
                       positions, structure_error, unsupported_media)
from migration_state import bind_plan, write_json


def attr(value):
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def img_tag_xml(img):
    if not img.get("src"):
        raise ValueError("img missing src token")
    attrs = " ".join(f'{key}="{attr(img.get(key))}"'
                     for key in ("src", "width", "height", "name", "caption") if img.get(key))
    return f"<img {attrs}/>"


def media_tag_xml(el):
    if el.tag == "img":
        return img_tag_xml(el)
    sources = el.findall("source")
    if len(sources) != 1 or not sources[0].get("token"):
        raise ValueError("figure must have one source with a token")
    source = sources[0]
    return (f'<figure view-type="{attr(el.get("view-type", "Preview"))}">'
            f'<source token="{attr(source.get("token"))}" name="{attr(source.get("name", ""))}"/>'
            '</figure>')


def strip_ids(el):
    for child in el.iter():
        child.attrib.pop("id", None)


def build_plan(src, tgt):
    plan = {key: [] for key in ("cell_inserts", "top_inserts", "manual_replaces",
                               "warnings", "skipped")}
    skipped = plan["skipped"]
    mismatch = structure_error(src, tgt)
    source, target = containers(src), containers(tgt)
    if mismatch:
        skipped.append({"path": "document", "reason": mismatch})
        return plan
    if unsupported_media(src, source) or unsupported_media(tgt, target):
        skipped.append({"path": "document", "reason": "media in an unsupported container"})
        return plan
    for path, parent in source.items():
        target_positions = positions(target[path])
        for index, ((_, left), (previous, right)) in enumerate(
                zip(positions(parent), target_positions)):
            wanted, existing = media_sequence(left), media_sequence(right)
            ref = f"{path} gap {index}"
            if len(existing) > len(wanted) or any(
                    media_error(s, t) for s, t in zip(wanted, existing)):
                skipped.append({"path": ref, "reason": "target media is not a verified prefix"})
                continue
            if len(existing) == len(wanted):
                continue
            # With a valid prefix, another alignment is possible if its last item
            # could instead match a later source item. Do not guess in that case.
            missing = wanted[len(existing):]
            if existing and any(not media_error(s, existing[-1]) for s in missing):
                skipped.append({"path": ref, "reason": "partial media matches multiple source positions"})
                continue
            try:
                content = "".join(media_tag_xml(el) for el in missing)
            except ValueError as exc:
                skipped.append({"path": ref, "reason": str(exc)})
                continue
            job = {"path": ref, "content": content, "media_count": len(missing)}
            if existing:
                anchor = existing[-1]
            elif previous is not None:
                anchor = previous
            else:
                anchor = next((el for el in right if el.get("id")), None)
            if anchor is not None and anchor.get("id"):
                key = "top_inserts" if path == "top-level" else "cell_inserts"
                plan[key].append(dict(job, anchor=anchor.get("id")))
                continue
            first_block = target_positions[1][0] if len(target_positions) > 1 else None
            first_li = (first_block.find("li") if first_block is not None
                        and first_block.tag in ("ul", "ol") else None)
            if index == 0 and path != "top-level" and first_li is not None and first_li.get("id"):
                replacement = copy.deepcopy(first_li)
                strip_ids(replacement)
                replacement.tail = None
                plan["manual_replaces"].append(dict(
                    job, block_id=first_li.get("id"),
                    content=content + ET.tostring(replacement, encoding="unicode")))
            elif (index == 0 and path != "top-level" and first_block is not None
                  and first_block.tag == "p" and first_block.get("id")):
                # Media precede the first paragraph in the source (no leading blank
                # anchor): replace the paragraph with the media followed by itself.
                replacement = copy.deepcopy(first_block)
                strip_ids(replacement)
                replacement.tail = None
                plan["manual_replaces"].append(dict(
                    job, block_id=first_block.get("id"),
                    content=content + ET.tostring(replacement, encoding="unicode")))
            else:
                skipped.append({"path": ref, "reason": "no safe target anchor with a block ID"})
    return plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", required=True)
    parser.add_argument("--tgt", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    src, tgt = read_document(args.src), read_document(args.tgt)
    plan = build_plan(parse(src["content"]), parse(tgt["content"]))
    write_json(args.out, bind_plan(plan, tgt, src))
    for key, jobs in plan.items():
        print(f"{key}: {len(jobs)}")
        if key in ("warnings", "skipped"):
            for job in jobs:
                print(" ", job)


if __name__ == "__main__":
    main()
