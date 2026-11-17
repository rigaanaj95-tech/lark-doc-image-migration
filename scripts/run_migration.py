#!/usr/bin/env python3
"""Run or resume the media migration against two stable document snapshots."""
import argparse
from pathlib import Path

from doc_model import MEDIA_TAGS, parse, special_tag, structure_error
from fetch_doc import fetch
from migration_state import PLAN_VERSION, bind_plan, exclusive_lock, fingerprint, load_json, write_json
from plan_cleanup import build_plan as cleanup_plan
from plan_media_inserts import build_plan as media_plan
from plan_special_cleanup import build_plan as special_plan
from run_batch import execute_batch
from verify import verify

STAGES = ("fetch", "special", "media", "cleanup", "verify")


def run_migration(args, wanted):
    workdir = Path(args.workdir)
    checkpoint_path = workdir / "checkpoint.json"
    binding = {"version": PLAN_VERSION, "source": args.src_url, "source_brand": args.src_brand,
               "target": args.tgt_url, "target_brand": "feishu",
               "skip_special": args.skip_special, "skip_cleanup": args.skip_cleanup}
    if checkpoint_path.exists():
        if not args.resume:
            raise SystemExit("workdir has a checkpoint; use --resume or a new workdir")
        checkpoint = load_json(checkpoint_path)
        if checkpoint.get("binding") != binding:
            raise SystemExit("checkpoint belongs to a different migration or plan version")
    else:
        if "fetch" not in wanted or any(workdir.glob("*_result.json")):
            raise SystemExit("initial fetch requires the fetch stage and a fresh workdir")
        checkpoint = {"binding": binding, "done": [], "plans": {}}

    def fetch_document(url, brand, filename, expected_id=None, expected_hash=None):
        response = fetch(url, brand=brand, stable=True, retries=args.retries)
        document = response["data"]["document"]
        if expected_id is not None and document["document_id"] != expected_id:
            raise SystemExit(f"document identity changed for {filename}")
        if expected_hash is not None and fingerprint(document["content"]) != expected_hash:
            raise SystemExit("source changed since migration started; review a fresh plan")
        write_json(workdir / filename, response)
        return document

    source = fetch_document(args.src_url, args.src_brand, "src.json",
                            checkpoint.get("source_id"), checkpoint.get("source_hash"))
    source_hash = fingerprint(source["content"])
    src = parse(source["content"])

    def fetch_target(filename="tgt.json"):
        document = fetch_document(args.tgt_url, "feishu", filename, checkpoint.get("target_id"))
        if source["document_id"] == document["document_id"]:
            raise SystemExit("source and target are the same document")
        target = parse(document["content"])
        mismatch = structure_error(src, target)
        if mismatch:
            raise SystemExit(mismatch)
        return document, target

    snapshot = fetch_target()
    if "fetch" not in checkpoint["done"]:
        initial, _ = snapshot
        checkpoint.update(source_id=source["document_id"], target_id=initial["document_id"],
                          source_hash=source_hash)
        checkpoint["done"].append("fetch")
        write_json(checkpoint_path, checkpoint)

    def mark(stage):
        checkpoint["done"].append(stage)
        write_json(checkpoint_path, checkpoint)
        print(f"[done] {stage}", flush=True)

    def checked_media(target):
        plan = media_plan(src, target)
        if plan["skipped"]:
            raise SystemExit(f"media plan has unresolved skips: {plan['skipped']}")
        if plan["warnings"] and not args.allow_warnings:
            raise SystemExit(f"media plan warnings: {plan['warnings']}")
        return plan

    def apply(tag, mode, planner, snapshot, src_path=None):
        plan_path = workdir / f"{tag}_plan.json"
        result_path = workdir / f"{tag}_result.json"
        digest = checkpoint["plans"].get(tag)
        if digest is None:
            if result_path.exists():
                raise SystemExit(f"journal without a checkpointed plan: {result_path}")
            document, target = snapshot
            revision = document.get("revision_id")
            if type(revision) is not int or revision < 0:
                raise SystemExit("stable target fetch did not return a usable revision ID")
            plan = bind_plan(planner(target), document, source)
            write_json(plan_path, plan)
            checkpoint["plans"][tag] = fingerprint(plan)
            write_json(checkpoint_path, checkpoint)
        else:
            plan = load_json(plan_path)
            if fingerprint(plan) != digest:
                raise SystemExit(f"checkpointed plan changed: {plan_path}")
        print(f"[batch] plan={plan_path} result={result_path}", flush=True)
        result = execute_batch(checkpoint["target_id"], plan, mode, workdir / f"{tag}.log",
                               result_path, retries=args.retries, delay=args.delay, resume=args.resume,
                               src_path=src_path)
        return fetch_target() if result["success"] or result.get("preflight_skipped") else snapshot

    def check(target, *, spacing=False, special=False):
        errors = verify(src, target, spacing=spacing, special=special)
        if errors:
            raise SystemExit("verification failed: " + "; ".join(errors[:30]))

    complete = checkpoint["done"]
    if "special" in wanted and not args.skip_special and "special" not in complete:
        snapshot = apply("special", "replace",
                         lambda target: {"replaces": special_plan(target)}, snapshot)
        _, target = snapshot
        if any(special_tag(el) for el in target.iter()):
            raise SystemExit("special cleanup did not remove all special tags")
        mark("special")

    if "media" in wanted and "media" not in complete:
        if "insert" not in checkpoint["plans"]:
            snapshot = apply("manual_replace", "replace",
                             lambda target: {"replaces": checked_media(target)["manual_replaces"]},
                             snapshot)

        def inserts(target):
            plan = checked_media(target)
            if plan["manual_replaces"]:
                raise SystemExit("manual media replacement did not resolve all positions")
            return plan

        snapshot = apply("insert", "insert", inserts, snapshot, src_path=workdir / "src.json")
        _, target = snapshot
        check(target)
        mark("media")

    if "cleanup" in wanted and not args.skip_cleanup and "cleanup" not in complete:
        def cleanup(target):
            plan = cleanup_plan(src, target)
            if plan["problems"]:
                raise SystemExit(f"cleanup plan has unresolved problems: {plan['problems']}")
            return plan

        snapshot = apply("cleanup", "cleanup", cleanup, snapshot)
        _, target = snapshot
        check(target, spacing=True)
        mark("cleanup")

    if "verify" in wanted:
        _, target = fetch_target("final.json")
        check(target, spacing=not args.skip_cleanup, special=not args.skip_special)
        counts = " ".join(f"{tag}={sum(1 for _ in target.iter(tag))}" for tag in MEDIA_TAGS)
        print(f"MIGRATION VERIFIED ({counts})", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--src-url", required=True)
    parser.add_argument("--tgt-url", required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--src-brand", default="lark", choices=["lark", "feishu"])
    parser.add_argument("--delay", type=float, default=4.0)
    parser.add_argument("--retries", type=int, default=6)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--allow-warnings", action="store_true")
    parser.add_argument("--skip-special", action="store_true")
    parser.add_argument("--skip-cleanup", action="store_true")
    parser.add_argument("--stages", default="all", help="comma-separated subset of " + ",".join(STAGES))
    args = parser.parse_args()
    wanted = set(STAGES if args.stages == "all" else args.stages.split(","))
    if wanted - set(STAGES) or args.retries < 1 or args.delay < 0:
        parser.error("invalid stages, retries or delay")
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(workdir / "migration.lock"):
        try:
            run_migration(args, wanted)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"migration stopped: {exc}")


if __name__ == "__main__":
    main()
