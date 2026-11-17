#!/usr/bin/env python3
"""Verify media position, ordering, available metadata and final cleanup."""
import argparse

from doc_model import compare_media, load_root, special_tag


def verify(src, tgt, *, spacing=True, special=True):
    errors = compare_media(src, tgt, spacing=spacing)
    remaining = sum(special_tag(el) for el in tgt.iter())
    if special and remaining:
        errors.append(f"target still has {remaining} special tags")
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", required=True)
    parser.add_argument("--tgt", required=True)
    parser.add_argument("--skip-special", action="store_true")
    parser.add_argument("--skip-cleanup", action="store_true")
    args = parser.parse_args()
    src, tgt = load_root(args.src), load_root(args.tgt)
    errors = verify(src, tgt, spacing=not args.skip_cleanup, special=not args.skip_special)
    for tag in ("img", "figure"):
        print(f"{tag}: source={len(list(src.iter(tag)))} target={len(list(tgt.iter(tag)))}")
    for error in errors[:30]:
        print("FAIL:", error)
    if errors:
        raise SystemExit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
