#!/usr/bin/env python3
"""Apply one immutable batch with a durable per-job journal."""
import argparse
import os
import subprocess
import time

from doc_model import parse, read_document
from fetch_doc import RATE_LIMIT_BACKOFF, fetch
from migration_state import (PLAN_VERSION, cli_env, cli_payload, error_category,
                             exclusive_lock, fingerprint, load_json, write_json)
from plan_media_inserts import build_plan as media_build_plan

BATCH_VERSION = 2


def reconcile_insert_jobs(jobs, plan, source_root, live_document, log):
    """Reconcile an immutable insert plan against the live target document.

    Gaps whose media already exist externally (for example a manual single-task
    test) are skipped. Any anchor/content drift or unverified target media stops
    the batch instead of writing against a stale plan.
    """
    target_id = plan.get("target_id") if isinstance(plan, dict) else None
    if target_id and live_document.get("document_id") != target_id:
        raise SystemExit("preflight fetched a different document than the plan target")
    fresh = media_build_plan(source_root, parse(live_document["content"]),
                             plan.get("local_media"))
    if fresh.get("skipped"):
        raise SystemExit(
            "preflight: live target media is not a verified prefix of the source; "
            f"inspect the document before writing: {fresh['skipped']}")
    if fresh.get("warnings"):
        raise SystemExit(f"preflight: live target produced media warnings: {fresh['warnings']}")
    if fresh.get("manual_replaces"):
        raise SystemExit(
            "preflight: live target has gaps without paragraph anchors; regenerate "
            "the plan and apply manual replacements before running the batch")
    fresh_by_ref = {
        item["path"]: item
        for key in ("cell_inserts", "top_inserts")
        for item in fresh.get(key, [])
    }
    old_refs = {job["ref"] for job in jobs}
    unexpected = sorted(set(fresh_by_ref) - old_refs)
    if unexpected:
        raise SystemExit(
            "preflight: live target requires inserts absent from the original plan; "
            f"regenerate the plan instead of reusing it: {unexpected}")
    pending, skipped = [], []
    for job in jobs:
        item = fresh_by_ref.get(job["ref"])
        if item is None:
            skipped.append(job)
            continue
        if item["anchor"] != job["block_id"] or item["content"] != job["content"]:
            raise SystemExit(
                f"preflight: target drifted at {job['ref']}; the live anchor or media "
                "differs from the plan, so re-fetch the target and regenerate the insert plan")
        pending.append(job)
    return pending, skipped


def preflight_insert(doc, jobs, plan, src_path, identity, brand, log):
    """Fetch the live target and drop jobs whose media are already present."""
    if not src_path:
        return jobs, []
    source = read_document(src_path)
    log(f"preflight: fetching live target {doc} against source snapshot {src_path}")
    live_document = fetch(doc, identity=identity, brand=brand, stable=True)["data"]["document"]
    planned_revision = plan.get("target_revision") if isinstance(plan, dict) else None
    log(f"preflight: planned revision={planned_revision} "
        f"live revision={live_document.get('revision_id')}")
    pending, skipped = reconcile_insert_jobs(
        jobs, plan, parse(source["content"]), live_document, log)
    for job in skipped:
        log(f"preflight skip {job['ref']}: media already present in the live document")
    return pending, skipped


def build_jobs(plan, mode):
    if isinstance(plan, dict) and any(plan.get(key) for key in ("skipped", "problems")):
        raise ValueError("plan contains unresolved items")
    jobs = []
    if mode == "replace":
        raw = plan if isinstance(plan, list) else (
            plan.get("replaces") or plan.get("manual_replaces") or [])
        for item in raw:
            if item.get("leftover"):
                raise ValueError("replacement leaves unresolved special tags")
            jobs.append({"kind": "replace", "ref": item.get("path") or item["block_id"],
                         "block_id": item["block_id"], "content": item["content"]})
    elif mode == "insert":
        if plan.get("manual_replaces"):
            raise ValueError("apply manual replacements, then fetch and regenerate the insert plan")
        for item in plan.get("cell_inserts", []) + plan.get("top_inserts", []):
            jobs.append({"kind": "insert", "ref": item.get("path") or item.get("label", "top"),
                         "block_id": item["anchor"], "content": item["content"]})
    else:
        for item in plan.get("delete", []):
            jobs.append({"kind": "delete", "ref": item["path"], "block_id": item["p_id"]})
        for item in plan.get("move", []):
            jobs.append({"kind": "move", "ref": item["path"], "block_id": item["anchor_media"],
                         "src_block_ids": item["p_id"]})
    seen = set()
    for job in jobs:
        if not job["block_id"] or ("src_block_ids" in job and not job["src_block_ids"]):
            raise ValueError("missing block ID")
        job_id = fingerprint({key: value for key, value in job.items() if key != "ref"})
        if job_id in seen:
            raise ValueError("plan contains duplicate write operations")
        seen.add(job_id)
        job["job_id"] = job_id
    return jobs


def build_cmd(doc, job, identity, revision):
    base = ["lark-cli", "docs", "+update", "--doc", doc, "--as", identity]
    commands = {"insert": "block_insert_after", "replace": "block_replace",
                "delete": "block_delete", "move": "block_move_after"}
    cmd = base + ["--command", commands[job["kind"]], "--block-id", job["block_id"]]
    if "content" in job:
        cmd.extend(["--content", job["content"]])
    if "src_block_ids" in job:
        cmd.extend(["--src-block-ids", job["src_block_ids"]])
    if revision is not None:
        cmd.extend(["--revision-id", str(revision)])
    return cmd


def run_once(cmd, brand):
    try:
        process = subprocess.run(cmd, capture_output=True, text=True, env=cli_env(brand), timeout=120)
    except subprocess.TimeoutExpired:
        return "transient", "write timed out; server outcome unknown", None
    except OSError as exc:
        return "parameter", str(exc), None
    payload, output = cli_payload(process)
    data = payload.get("data") or {}
    if payload.get("ok") is True or data.get("result"):
        if (payload.get("ok") is True and process.returncode == 0
                and data.get("result") == "success" and not data.get("warnings")):
            return "success", "ok", (data.get("document") or {}).get("revision_id")
        return "unknown", f"result={data.get('result')} warnings={data.get('warnings')}", None
    error = payload.get("error")
    category = error_category(payload, "" if isinstance(error, dict) else output)
    if not isinstance(error, dict) and category != "transient":
        # An unstructured response cannot establish that the server rejected the write.
        category = "unknown"
    return category, output[:300], None


def execute_batch(doc, plan, mode, log_path, result_path, *, identity="user", brand="feishu",
                  retries=6, delay=0, resume=False, resolution=None, verified_revision=None,
                  src_path=None):
    jobs = build_jobs(plan, mode)
    if isinstance(plan, dict) and plan.get("target_id") and plan["target_id"] != doc:
        raise SystemExit("plan target document ID does not match --doc")
    revision = plan.get("target_revision") if isinstance(plan, dict) else None
    if isinstance(plan, dict) and "plan_version" in plan:
        if plan["plan_version"] != PLAN_VERSION:
            raise SystemExit("unsupported plan version")
        if not plan.get("target_id") or revision is None:
            raise SystemExit("plan lacks the target document ID or revision")
    if revision is not None and (type(revision) is not int or revision < 0):
        raise SystemExit("invalid target revision")
    binding = {"version": BATCH_VERSION, "doc": doc, "brand": brand, "identity": identity,
               "mode": mode, "plan": fingerprint(plan)}
    with exclusive_lock(str(result_path) + ".lock"):
        state = {"binding": binding, "total": len(jobs), "success": 0, "failed": [],
                 "done_job_ids": [], "in_flight": None, "revision": revision,
                 "preflight_skipped": []}
        if os.path.exists(result_path):
            if not resume:
                raise SystemExit("batch journal exists; use --resume with the original plan")
            state = load_json(result_path)
            if state.get("binding") != binding:
                raise SystemExit("batch journal belongs to a different document, plan or version")
        done = set(state["done_job_ids"])
        known_ids = {job["job_id"] for job in jobs}
        if not done <= known_ids or state["success"] != len(done):
            raise SystemExit("batch journal contains invalid completed jobs")
        pending = state["in_flight"]
        if resolution:
            job_id, outcome = resolution
            if (not resume or job_id not in known_ids or job_id in done or not pending
                    or pending["job_id"] != job_id or outcome not in ("applied", "not-applied")):
                raise SystemExit("resolution must match the in-flight job ID")
            if outcome == "applied":
                if state["revision"] is not None:
                    if verified_revision is None or verified_revision <= state["revision"]:
                        raise SystemExit("supply the updated --verified-revision from a stable fetch")
                    state["revision"] = verified_revision
                done.add(job_id)
            state.update(in_flight=None, done_job_ids=sorted(done), success=len(done), failed=[])
            write_json(result_path, state)
            # Separate reconciliation from execution so it cannot trigger a write.
            return state
        if pending:
            raise SystemExit(f"unknown outcome for job {pending['job_id']}; reconcile before resuming")

        def log(message):
            line = f"[{time.strftime('%H:%M:%S')}] {message}"
            print(line, flush=True)
            with open(log_path, "a", encoding="utf-8") as file:
                file.write(line + "\n")

        pending_jobs = jobs
        if mode == "insert":
            pending_jobs, skipped_jobs = preflight_insert(
                doc, jobs, plan, src_path, identity, brand, log)
            skipped_ids = {job["job_id"] for job in skipped_jobs}
            state["preflight_skipped"] = sorted(
                set(state.get("preflight_skipped", [])) | skipped_ids)
            write_json(result_path, state)

        sent = False
        for job in pending_jobs:
            job_id = job["job_id"]
            if job_id in done:
                continue
            if delay and sent:
                time.sleep(delay)
            for attempt in range(retries):
                state.update(in_flight=job, failed=[])
                write_json(result_path, state)
                revision = state["revision"]
                category, detail, new_revision = run_once(build_cmd(doc, job, identity, revision), brand)
                if (category == "success" and revision is not None
                        and (type(new_revision) is not int or new_revision <= revision)):
                    category, detail = "unknown", "write reported success without a usable revision"
                sent = True
                if category == "success":
                    done.add(job_id)
                    if revision is not None:
                        state["revision"] = new_revision
                    state.update(in_flight=None, done_job_ids=sorted(done), success=len(done))
                elif category in ("rate_limit", "permission", "parameter"):
                    state["in_flight"] = None
                if category != "success":
                    state["failed"] = [{"job_id": job_id, "category": category, "error": detail}]
                write_json(result_path, state)
                if category != "rate_limit" or attempt + 1 == retries:
                    break
                wait = RATE_LIMIT_BACKOFF[min(attempt, len(RATE_LIMIT_BACKOFF) - 1)]
                log(f"{job['ref']} rate limited, cooldown {wait}s")
                time.sleep(wait)
            if category != "success":
                log(f"{job['ref']} {job_id}: {category}: {detail}")
                raise SystemExit(1)
        write_json(result_path, state)
        skipped_count = len(state.get("preflight_skipped", []))
        log(f"finished success={len(done)}/{len(jobs)} skipped={skipped_count}")
        return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", required=True)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--mode", required=True, choices=["insert", "cleanup", "replace"])
    parser.add_argument("--log", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--as", dest="identity", default="user")
    parser.add_argument("--brand", default="feishu", choices=["lark", "feishu"])
    parser.add_argument("--retries", type=int, default=6)
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--resolve-unknown", nargs=2, metavar=("JOB_ID", "OUTCOME"),
                        help="record applied or not-applied after inspecting the live target; exit")
    parser.add_argument("--verified-revision", type=int)
    parser.add_argument("--src",
                        help="source snapshot JSON; enables insert-mode preflight that skips "
                             "jobs already applied to the live target")
    args = parser.parse_args()
    if args.retries < 1 or args.delay < 0:
        parser.error("retries must be positive and delay non-negative")
    try:
        execute_batch(args.doc, load_json(args.plan), args.mode, args.log, args.result,
                      identity=args.identity, brand=args.brand, retries=args.retries,
                      delay=args.delay, resume=args.resume, resolution=args.resolve_unknown,
                      verified_revision=args.verified_revision, src_path=args.src)
    except ValueError as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
