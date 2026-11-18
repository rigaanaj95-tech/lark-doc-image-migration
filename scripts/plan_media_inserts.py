#!/usr/bin/env python3
"""Plan media runs after aligned blocks, including in table cells and columns."""
import argparse
import copy
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from doc_model import (containers, parse, read_document, media_error, media_sequence,
                       positions, structure_error, unsupported_media)
from migration_state import bind_plan, load_json, write_json


def attr(value):
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def img_tag_xml(img, local_media=None):
    token = img.get("src")
    if not token:
        raise ValueError("img missing src token")
    fields = ("width", "height", "name", "caption")
    if local_media is not None:
        path = local_media.get(token)
        if not path:
            raise ValueError(f"no local file downloaded for img token {token}")
        ref = f'path="@/{path.lstrip("/")}"'
    else:
        ref = f'src="{attr(token)}"'
    attrs = " ".join(f'{key}="{attr(img.get(key))}"'
                     for key in fields if img.get(key))
    return f"<img {ref}{(' ' + attrs) if attrs else ''}/>"


def media_tag_xml(el, local_media=None):
    if el.tag == "img":
        return img_tag_xml(el, local_media)
    sources = el.findall("source")
    if len(sources) != 1 or not sources[0].get("token"):
        raise ValueError("figure must have one source with a token")
    source = sources[0]
    token = source.get("token")
    if local_media is not None:
        path = local_media.get(token)
        if not path:
            raise ValueError(f"no local file downloaded for source token {token}")
        ref = f'path="@/{path.lstrip("/")}"'
    else:
        ref = f'token="{attr(token)}"'
    return (f'<figure view-type="{attr(el.get("view-type", "Preview"))}">'
            f'<source {ref} name="{attr(source.get("name", ""))}"/>'
            '</figure>')


def strip_ids(el):
    for child in el.iter():
        child.attrib.pop("id", None)


def build_plan(src, tgt, local_media=None):
    plan = {key: [] for key in ("cell_inserts", "top_inserts", "manual_replaces",
                               "warnings", "skipped")}
    if local_media is not None:
        # embedded so an immutable plan and its preflight resolve the same files
        plan["local_media"] = dict(local_media)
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
                content = "".join(media_tag_xml(el, local_media) for el in missing)
            except ValueError as exc:
                skipped.append({"path": ref, "reason": str(exc)})
                continue
            job = {"path": ref, "content": content, "media_count": len(missing)}
            if existing:
                anchor = existing[-1]
            elif previous is not None and previous.get("id"):
                anchor = previous
            else:
                anchor = next((el for el in right if el.get("id")), None)
            if anchor is not None and anchor.get("id"):
                key = "top_inserts" if path == "top-level" else "cell_inserts"
                plan[key].append(dict(job, anchor=anchor.get("id")))
                continue
            # No block with an id to insert after (for example the anchor is a
            # <ul>/<ol> that carries its ids on <li> children, or it is the first
            # gap). Replace the next identifiable block with the media followed by
            # the original block.
            candidate = None
            if index + 1 < len(target_positions):
                nxt = target_positions[index + 1][0]
                if nxt is not None:
                    if nxt.tag in ("p", "li") and nxt.get("id"):
                        candidate = nxt
                    elif nxt.tag in ("ul", "ol"):
                        candidate = next((el for el in nxt.iter("li") if el.get("id")), None)
            if candidate is not None:
                replacement = copy.deepcopy(candidate)
                strip_ids(replacement)
                replacement.tail = None
                plan["manual_replaces"].append(dict(
                    job, block_id=candidate.get("id"),
                    content=content + ET.tostring(replacement, encoding="unicode")))
            else:
                skipped.append({"path": ref, "reason": "no safe target anchor with a block ID"})
    return plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", required=True)
    parser.add_argument("--tgt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--media-journal",
                        help="download_result.json from a preview-based fetch; emits "
                             "path=\"@local\" media instead of cross-document token copies")
    args = parser.parse_args()
    src, tgt = read_document(args.src), read_document(args.tgt)
    local_media = None
    if args.media_journal:
        journal = load_json(args.media_journal)
        if journal.get("failed"):
            raise SystemExit("media journal has failed downloads; resolve before planning")
        local_media = {token: item["path"] for token, item in journal["done"].items()}
    plan = build_plan(parse(src["content"]), parse(tgt["content"]), local_media)
    write_json(args.out, bind_plan(plan, tgt, src))
    for key, jobs in plan.items():
        if key == "local_media":
            print(f"{key}: {len(jobs)}")
            continue
        print(f"{key}: {len(jobs)}")
        if key in ("warnings", "skipped"):
            for job in jobs:
                print(" ", job)


if __name__ == "__main__":
    main()
