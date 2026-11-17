import json
import subprocess

import pytest

from migration_state import load_json
from run_batch import build_jobs, execute_batch


def response(payload, code=0):
    return subprocess.CompletedProcess([], code, stdout=json.dumps(payload), stderr="")


def success(revision):
    return response({"ok": True, "data": {"result": "success",
                                         "document": {"revision_id": revision}}})


@pytest.fixture
def batch(tmp_path):
    plan = {"target_id": "target", "target_revision": 7, "top_inserts": [
        {"label": "同名", "anchor": "anchor-a", "content": '<img src="a"/>'},
        {"label": "同名", "anchor": "anchor-b", "content": '<img src="b"/>'},
    ]}

    def run(**kwargs):
        return execute_batch("target", plan, "insert", tmp_path / "batch.log",
                             tmp_path / "result.json", **kwargs)

    return plan, tmp_path / "result.json", run


def test_rate_limit_retries_and_same_ref_jobs_both_run(monkeypatch, batch):
    plan, _, run = batch
    assert len({job["job_id"] for job in build_jobs(plan, "insert")}) == 2
    replies = iter([response({"ok": False, "error": {"code": "99991400"}}, 1),
                    success(8), success(9)])
    revisions = []
    sleeps = []

    def cli(cmd, **kwargs):
        revisions.append(cmd[cmd.index("--revision-id") + 1])
        return next(replies)

    monkeypatch.setattr(subprocess, "run", cli)
    monkeypatch.setattr("run_batch.time.sleep", sleeps.append)
    assert run()["success"] == 2
    assert revisions == ["7", "7", "8"]
    assert sleeps == [15]
    assert run(resume=True)["success"] == 2


@pytest.mark.parametrize("payload, category", [
    ({"ok": False, "error": {"code": 4030004}}, "permission"),
    ({"ok": False, "error": {"message": "invalid argument"}}, "parameter"),
    ({"ok": False, "error": {"message": "connection reset"}}, "transient"),
    ({"ok": True, "data": {"result": "partial_success"}}, "unknown"),
    ({"ok": True, "data": {"result": "success", "warnings": ["changed format"]}}, "unknown"),
])
def test_failed_requests_not_retried(monkeypatch, batch, payload, category):
    _, result, run = batch
    calls = []
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **kw: calls.append(a) or response(payload, 1))
    with pytest.raises(SystemExit):
        run()
    assert len(calls) == 1
    journal = load_json(result)
    assert journal["failed"][0]["category"] == category
    assert bool(journal["in_flight"]) == (category in ("transient", "unknown"))


def test_crash_after_dispatch_blocks_replay_until_outcome_resolved(monkeypatch, batch):
    _, result, run = batch
    calls = []

    def cli(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return success(9)

    monkeypatch.setattr(subprocess, "run", cli)
    with pytest.raises(KeyboardInterrupt):
        run()
    pending = load_json(result)["in_flight"]["job_id"]
    with pytest.raises(SystemExit, match="unknown outcome"):
        run(resume=True)
    assert len(calls) == 1
    with pytest.raises(SystemExit, match="journal exists"):
        run()
    assert len(calls) == 1
    run(resume=True, resolution=(pending, "applied"), verified_revision=8)
    assert len(calls) == 1
    assert run(resume=True)["success"] == 2
    assert calls[1][calls[1].index("--block-id") + 1] == "anchor-b"
    assert calls[1][calls[1].index("--revision-id") + 1] == "8"


def test_changed_plan_and_legacy_resume_are_refused(monkeypatch, batch):
    plan, result, run = batch
    replies = iter([success(8), success(9)])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: next(replies))
    run()
    plan["top_inserts"][1]["content"] = '<img src="different"/>'
    with pytest.raises(SystemExit, match="different document, plan or version"):
        run(resume=True)
    result.write_text('{"done_refs":["同名"]}', encoding="utf-8")
    with pytest.raises(SystemExit, match="different document, plan or version"):
        run(resume=True)


def test_timeout_is_unknown_and_does_not_retry_or_replay(monkeypatch, batch):
    _, result, run = batch
    calls = []

    def cli(cmd, **kwargs):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", cli)
    with pytest.raises(SystemExit):
        run()
    assert load_json(result)["failed"][0]["category"] == "transient"
    with pytest.raises(SystemExit, match="unknown outcome"):
        run(resume=True)
    assert len(calls) == 1


def test_generated_plan_requires_its_original_document_and_revision(batch):
    from migration_state import PLAN_VERSION

    plan, _, run = batch
    plan.update(plan_version=PLAN_VERSION, target_id="another-target")
    with pytest.raises(SystemExit, match="target document ID does not match"):
        run()
    plan.update(target_id="target", target_revision=None)
    with pytest.raises(SystemExit, match="lacks the target"):
        run()
    plan.update(plan_version=-1)
    with pytest.raises(SystemExit, match="unsupported plan version"):
        run()
