#!/usr/bin/env python3
"""End-to-end Lark doc media migration orchestrator with checkpoint/resume.

Collapses the six skill stages (fetch -> special-tag cleanup -> media plan/insert ->
empty-paragraph cleanup -> verify) into one command, eliminating agent round-trips.
Each stage re-fetches the target before planning because block ids change on writes.

Usage:
  python3 run_migration.py --src-url <lark_doc> --tgt-url <feishu_doc> \
      --workdir /tmp/mig [--src-brand lark] [--delay 4] [--resume] \
      [--allow-warnings] [--skip-special] [--skip-cleanup]

Stage outputs live in --workdir; checkpoint.json records finished stages so an
interrupted run resumes without redoing successful writes (run_batch --resume also
skips individual finished refs).
"""
import argparse
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SPECIAL_TAGS = (r"<a\b", r'type="user"', r'type="doc"')


def run(cmd, **kw):
    print(f"\n$ {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd, check=False, capture_output=True, text=True, **kw)


def py(script, *args):
    return [sys.executable, os.path.join(SCRIPT_DIR, script), *args]


def count_special(content):
    import re
    return sum(len(re.findall(p, content)) for p in SPECIAL_TAGS)


def table_count(path):
    content = json.load(open(path, encoding="utf-8"))["data"]["document"]["content"]
    return len(list(ET.fromstring("<root>" + content + "</root>").iter("table")))


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src-url", required=True)
    ap.add_argument("--tgt-url", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--src-brand", default="lark", choices=["lark", "feishu"])
    ap.add_argument("--delay", type=float, default=4.0)
    ap.add_argument("--retries", type=int, default=6)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--allow-warnings", action="store_true",
                    help="proceed with media batch even when planner emits warnings")
    ap.add_argument("--skip-special", action="store_true")
    ap.add_argument("--skip-cleanup", action="store_true")
    ap.add_argument("--stages", default="all",
                    help="comma subset: fetch,special,media,cleanup,verify")
    args = ap.parse_args()

    os.makedirs(args.workdir, exist_ok=True)
    cp_path = os.path.join(args.workdir, "checkpoint.json")
    checkpoint = {}
    if args.resume and os.path.exists(cp_path):
        checkpoint = load_json(cp_path)
    wanted = set(args.stages.split(",")) if args.stages != "all" else \
        {"fetch", "special", "media", "cleanup", "verify"}

    def done(stage):
        return args.resume and checkpoint.get(stage) == "done"

    def mark(stage):
        checkpoint[stage] = "done"
        json.dump(checkpoint, open(cp_path, "w"), ensure_ascii=False, indent=2)

    def batch(plan, mode, tag):
        result = os.path.join(args.workdir, f"{tag}_result.json")
        log = os.path.join(args.workdir, f"{tag}.log")
        cmd = py("run_batch.py", "--doc", args.tgt_url, "--plan", plan,
                 "--mode", mode, "--log", log, "--result", result,
                 "--delay", str(args.delay), "--retries", str(args.retries))
        if args.resume:
            cmd.append("--resume")
        r = run(cmd)
        print(r.stdout[-1500:] if r.stdout else r.stderr[-1500:])
        if r.returncode != 0:
            raise SystemExit(f"stage {tag} failed; inspect {result} and re-run with --resume")
        return result

    src = os.path.join(args.workdir, "src.json")
    tgt = os.path.join(args.workdir, "tgt.json")

    # Stage 1: validated fetches
    if "fetch" in wanted and not done("fetch"):
        r = run(py("fetch_doc.py", "--doc", args.src_url, "--out", src,
                   "--brand", args.src_brand))
        if r.returncode != 0:
            raise SystemExit("source fetch failed (permission? brand?)")
        r = run(py("fetch_doc.py", "--doc", args.tgt_url, "--out", tgt,
                   "--brand", "feishu", "--stable"))
        if r.returncode != 0:
            raise SystemExit("target fetch failed validation; retry later")
        s_tables, t_tables = table_count(src), table_count(tgt)
        print(f"structure gate: source tables={s_tables} target tables={t_tables}")
        if s_tables != t_tables:
            raise SystemExit(
                "table count mismatch — align text structure first (see skill step 1), "
                "then re-run with --resume")
        mark("fetch")

    # Stage 2: special-tag cleanup (block_replace), then refetch target
    if "special" in wanted and not args.skip_special and not done("special"):
        if count_special(load_json(tgt)["data"]["document"]["content"]) > 0:
            plan = os.path.join(args.workdir, "special_cleanup.json")
            r = run(py("plan_special_cleanup.py", "--tgt", tgt, "--out", plan))
            print(r.stdout)
            if r.returncode == 0 and os.path.exists(plan) and load_json(plan):
                batch(plan, "replace", "special")
                time.sleep(2)
                run(py("fetch_doc.py", "--doc", args.tgt_url, "--out", tgt,
                       "--brand", "feishu", "--stable"))
        else:
            print("no special tags found, skipping cleanup")
        mark("special")

    # Stage 3: media plan + insert (cell/top inserts and manual replaces)
    if "media" in wanted and not done("media"):
        plan_path = os.path.join(args.workdir, "media_plan.json")
        r = run(py("plan_media_inserts.py", "--src", src, "--tgt", tgt, "--out", plan_path))
        print(r.stdout)
        if r.returncode != 0:
            raise SystemExit("media planning failed")
        plan = load_json(plan_path)
        if plan.get("warnings") and not args.allow_warnings:
            raise SystemExit("planner warnings present; confirm alignment then re-run --allow-warnings")
        if plan.get("skipped"):
            print("UNRESOLVED SKIPS:", json.dumps(plan["skipped"], ensure_ascii=False))
        if plan.get("manual_replaces"):
            mr = os.path.join(args.workdir, "manual_replaces.json")
            json.dump({"replaces": plan["manual_replaces"]}, open(mr, "w"), ensure_ascii=False)
            batch(mr, "replace", "manual_replace")
            time.sleep(2)
            run(py("fetch_doc.py", "--doc", args.tgt_url, "--out", tgt,
                   "--brand", "feishu", "--stable"))
            r = run(py("plan_media_inserts.py", "--src", src, "--tgt", tgt, "--out", plan_path))
            print(r.stdout)
        insert_plan = {
            "cell_inserts": load_json(plan_path).get("cell_inserts", []),
            "top_inserts": load_json(plan_path).get("top_inserts", []),
        }
        if insert_plan["cell_inserts"] or insert_plan["top_inserts"]:
            ip = os.path.join(args.workdir, "insert_plan.json")
            json.dump(insert_plan, open(ip, "w"), ensure_ascii=False)
            batch(ip, "insert", "insert")
            time.sleep(2)
            run(py("fetch_doc.py", "--doc", args.tgt_url, "--out", tgt,
                   "--brand", "feishu", "--stable"))
        mark("media")

    # Stage 4: empty-paragraph cleanup
    if "cleanup" in wanted and not args.skip_cleanup and not done("cleanup"):
        cp = os.path.join(args.workdir, "cleanup_plan.json")
        r = run(py("plan_cleanup.py", "--src", src, "--tgt", tgt, "--out", cp))
        print(r.stdout)
        cplan = load_json(cp)
        if cplan.get("delete") or cplan.get("move"):
            batch(cp, "cleanup", "cleanup")
            time.sleep(2)
            run(py("fetch_doc.py", "--doc", args.tgt_url, "--out", tgt,
                   "--brand", "feishu", "--stable"))
        mark("cleanup")

    # Stage 5: verification
    if "verify" in wanted:
        final = os.path.join(args.workdir, "final.json")
        r = run(py("fetch_doc.py", "--doc", args.tgt_url, "--out", final,
                   "--brand", "feishu", "--stable"))
        if r.returncode != 0:
            raise SystemExit("final fetch failed")
        r = run(py("verify.py", "--src", src, "--tgt", final))
        print(r.stdout)
        if r.returncode != 0:
            raise SystemExit("verification failed; inspect output above")
        print("\nMIGRATION COMPLETE")


if __name__ == "__main__":
    main()
