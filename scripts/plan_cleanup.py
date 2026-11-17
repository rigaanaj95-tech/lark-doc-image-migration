#!/usr/bin/env python3
"""Restore source blank paragraph positions around media in cells and columns."""
import argparse

from doc_model import (blank_groups, compare_media, containers, parse, read_document,
                       media_sequence, positions)
from migration_state import bind_plan, write_json


def build_plan(src, tgt):
    plan = {"delete": [], "move": [], "problems": compare_media(src, tgt)}
    if plan["problems"]:
        return plan
    source, target = containers(src), containers(tgt)
    for path, parent in source.items():
        if path == "top-level":
            continue
        for index, ((_, left), (target_previous, right)) in enumerate(
                zip(positions(parent), positions(target[path]))):
            media = media_sequence(right)
            if not media:
                continue
            ref = f"{path} gap {index}"
            surplus, destinations = [], []
            anchors = [target_previous, *media]
            for ordinal, (expected, actual) in enumerate(zip(blank_groups(left), blank_groups(right))):
                surplus.extend(actual[len(expected):])
                missing = len(expected) - len(actual)
                anchor = anchors[ordinal]
                if missing > 0:
                    destinations.extend([anchor] * missing)
            if (len(destinations) > len(surplus)
                    or any(el is None or not el.get("id") for el in destinations)
                    or any(not el.get("id") for el in surplus)):
                plan["problems"].append(f"{ref}: cannot restore blank paragraphs with existing blocks")
                continue
            for el, anchor in zip(surplus, destinations):
                plan["move"].append({"path": ref, "p_id": el.get("id"),
                                     "anchor_media": anchor.get("id")})
            for el in surplus[len(destinations):]:
                plan["delete"].append({"path": ref, "p_id": el.get("id")})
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
    for key, items in plan.items():
        print(f"{key}: {len(items)}")
    for problem in plan["problems"]:
        print(" ", problem)


if __name__ == "__main__":
    main()
