#!/usr/bin/env python3
"""Execute lark-cli doc block updates in sequence with retry, rate-limit backoff,
incremental progress and resume.

Modes:
  insert   reads a plan from plan_media_inserts.py
           runs: docs +update --command block_insert_after --block-id <anchor>
                 --content <img.../> or <figure><source.../></figure>
  cleanup  reads a plan from plan_cleanup.py
           delete: docs +update --command block_delete --block-id <p_id>
           move:   docs +update --command block_move_after --block-id <anchor_media> --src-block-ids <p_id>
  replace  reads plan_special_cleanup.py output (a bare list) OR a dict containing
           "replaces"/"manual_replaces"; each job needs block_id + content
           runs: docs +update --command block_replace

Rate limiting (99991400) uses a longer dedicated backoff schedule so batches self-heal
without manual sleeps. The result file is rewritten after every job, so --resume can
skip already-finished refs after an interruption.

Usage:
  python3 run_batch.py --doc <document_id> --plan plan.json --mode insert \
      --log run.log --result result.json [--delay 4] [--resume]
"""
import argparse
import json
import os
import subprocess
import time

# Dedicated cooldown (seconds) for rate-limit errors; generic errors use 5*attempt.
RATE_LIMIT_BACKOFF = [15, 30, 45, 60, 90, 90, 120, 120]


def build_jobs(plan, mode):
    jobs = []
    if mode == "replace":
        raw = plan if isinstance(plan, list) else (
            plan.get("replaces") or plan.get("manual_replaces") or [])
        for item in raw:
            jobs.append({
                "kind": "replace",
                "ref": item.get("path") or item.get("block_id", "")[:14],
                "block_id": item["block_id"], "content": item["content"],
            })
        return jobs
    if mode == "insert":
        for item in plan.get("cell_inserts", []):
            jobs.append({
                "kind": "insert", "ref": item["path"],
                "block_id": item["anchor"], "content": item["content"],
            })
        for item in plan.get("top_inserts", []):
            jobs.append({
                "kind": "insert", "ref": item.get("label", "top"),
                "block_id": item["anchor"], "content": item["content"],
            })
        return jobs
    # cleanup
    for item in plan.get("delete", []):
        jobs.append({
            "kind": "delete", "ref": item["path"],
            "block_id": item["p_id"], "content": None,
        })
    for item in plan.get("move", []):
        jobs.append({
            "kind": "move", "ref": item["path"],
            "block_id": item["anchor_media"], "src_block_ids": item["p_id"],
        })
    return jobs


def build_cmd(doc, job, identity):
    base = ["lark-cli", "docs", "+update", "--doc", doc, "--as", identity]
    if job["kind"] in ("insert", "replace"):
        command = "block_insert_after" if job["kind"] == "insert" else "block_replace"
        return base + ["--command", command,
                       "--block-id", job["block_id"], "--content", job["content"]]
    if job["kind"] == "delete":
        return base + ["--command", "block_delete", "--block-id", job["block_id"]]
    return base + ["--command", "block_move_after",
                   "--block-id", job["block_id"],
                   "--src-block-ids", job["src_block_ids"]]


def run_once(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = p.stdout or p.stderr
    try:
        data = json.loads(out)
    except Exception:
        return False, f"non-json output: {out[:160]}", False
    if data.get("ok") and data.get("data", {}).get("result") == "success":
        return True, "ok", False
    err = data.get("error", {})
    code = err.get("code")
    is_rate_limit = code == 99991400
    warn = data.get("data", {}).get("warnings")
    return False, f"code={code} warn={warn} {err.get('message', '')[:120]}", is_rate_limit


def write_result(path, total, ok_count, failed, done_refs):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"total": total, "success": ok_count,
                   "failed": failed, "done_refs": sorted(done_refs)}, f,
                  ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--mode", required=True, choices=["insert", "cleanup", "replace"])
    ap.add_argument("--log", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--as", dest="identity", default="user")
    ap.add_argument("--retries", type=int, default=6)
    ap.add_argument("--delay", type=float, default=0,
                    help="seconds to wait before each request to avoid rate limits")
    ap.add_argument("--resume", action="store_true",
                    help="skip refs already marked successful in the result file")
    args = ap.parse_args()

    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    jobs = build_jobs(plan, args.mode)
    total = len(jobs)

    done_refs = set()
    if args.resume and os.path.exists(args.result):
        with open(args.result, encoding="utf-8") as f:
            prev = json.load(f)
        done_refs = set(prev.get("done_refs", []))
        if done_refs:
            print(f"[resume] {len(done_refs)} refs already succeeded, skipping", flush=True)

    failed = []
    ok_count = 0

    def log(msg):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        with open(args.log, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    log(f"start mode={args.mode} total={total}")
    for idx, job in enumerate(jobs, 1):
        if job["ref"] in done_refs:
            ok_count += 1
            continue
        if args.delay and idx > 1:
            time.sleep(args.delay)
        cmd = build_cmd(args.doc, job, args.identity)
        success, last, rate_limited = False, "", False
        for attempt in range(1, args.retries + 1):
            success, last, rate_limited = run_once(cmd)
            if success:
                break
            if rate_limited:
                wait = RATE_LIMIT_BACKOFF[min(attempt - 1, len(RATE_LIMIT_BACKOFF) - 1)]
                log(f"[{idx}/{total}] rate limited, cooldown {wait}s "
                    f"(attempt {attempt}/{args.retries})")
            else:
                wait = 5 * attempt
            time.sleep(wait)
        if success:
            ok_count += 1
            done_refs.add(job["ref"])
            if idx % 10 == 0 or idx == total:
                log(f"[{idx}/{total}] done {ok_count}")
        else:
            failed.append({"job": job, "err": last})
            log(f"[{idx}/{total}] FAIL {job['kind']} {job['ref']} -> {last}")
        write_result(args.result, total, ok_count, failed, done_refs)

    log(f"finished success={ok_count}/{total} failed={len(failed)}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
