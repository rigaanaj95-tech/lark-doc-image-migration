import json
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

import fetch_doc
import run_migration
from doc_model import parse
from migration_state import load_json


SOURCE = ('<title>示例</title><p><a href="https://example.test">正文</a></p>'
          '<img src="src" width="10" height="20"/>'
          '<table><tbody><tr><td><img src="cell-src" width="44" height="55"/>'
          '</td></tr></tbody></table>')
TARGET = ('<title id="title">示例</title><p id="text"><a href="https://example.test">正文</a></p>'
          '<table id="table"><tbody><tr><td><p id="blank"/></td></tr></tbody></table>')


class FakeLark:
    def __init__(self):
        self.source = SOURCE
        self.target = TARGET
        self.revision = 1
        self.writes = []
        self.fetches = []
        self.fail_after_write = None
        self.fail_fetch = False

    def __call__(self, cmd, **kwargs):
        def arg(flag):
            return cmd[cmd.index(flag) + 1]

        doc = arg("--doc")
        if cmd[2] == "+fetch":
            self.fetches.append((doc, kwargs["env"]["LARKSUITE_CLI_BRAND"]))
            if doc == "target-url" and self.fail_fetch:
                return self.reply({"ok": False, "error": {"message": "connection reset"}}, 1)
            source = doc == "source-url"
            document = {"document_id": "source-id" if source else "target-id",
                        "revision_id": 1 if source else self.revision,
                        "content": self.source if source else self.target}
            return self.reply({"ok": True, "data": {"document": document}})

        assert doc == "target-id"
        assert kwargs["env"]["LARKSUITE_CLI_BRAND"] == "feishu"
        assert int(arg("--revision-id")) == self.revision
        root = parse(self.target)
        anchor = arg("--block-id")
        parent, block = next((el, child) for el in root.iter() for child in el
                             if child.get("id") == anchor)
        command = arg("--command")
        index = list(parent).index(block)
        if command in ("block_replace", "block_delete"):
            parent.remove(block)
        if command in ("block_replace", "block_insert_after"):
            offset = index + (command == "block_insert_after")
            for i, child in enumerate(parse(arg("--content"))):
                child.set("id", f"new-{self.revision}-{i}")
                if child.tag == "img":
                    child.set("src", "new-" + child.get("src"))
                parent.insert(offset + i, child)
        self.target = "".join(ET.tostring(el, encoding="unicode") for el in root)
        self.revision += 1
        self.writes.append((command, anchor))
        if command == self.fail_after_write:
            self.fail_fetch = True
        return self.reply({"ok": True, "data": {
            "result": "success", "document": {"revision_id": self.revision}}})

    @staticmethod
    def reply(payload, returncode=0):
        return subprocess.CompletedProcess([], returncode, stdout=json.dumps(payload), stderr="")


@pytest.fixture
def run(tmp_path, monkeypatch):
    cli = FakeLark()
    monkeypatch.setattr(subprocess, "run", cli)

    def migrate(*flags, src="source-url", tgt="target-url"):
        monkeypatch.setattr(sys, "argv", ["run_migration.py", "--src-url", src,
            "--tgt-url", tgt, "--workdir", str(tmp_path), "--retries", "1", *flags])
        run_migration.main()

    return cli, migrate, tmp_path / "checkpoint.json"


def test_full_migration_is_verified_and_resume_has_no_writes(run, capsys):
    cli, migrate, checkpoint = run
    migrate()
    assert load_json(checkpoint)["done"] == ["fetch", "special", "media", "cleanup"]
    assert cli.fetches[:4] == [("source-url", "lark")] * 2 + [("target-url", "feishu")] * 2
    assert cli.writes == [("block_replace", "text"), ("block_insert_after", "blank"),
                          ("block_insert_after", "new-1-0"), ("block_delete", "blank")]
    assert "MIGRATION VERIFIED" in capsys.readouterr().out
    migrate("--resume")
    assert len(cli.writes) == 4


@pytest.mark.parametrize("command, stage", [
    ("block_replace", "special"), ("block_insert_after", "media"), ("block_delete", "cleanup")
])
def test_critical_refetch_failure_does_not_mark_stage_done(run, command, stage):
    cli, migrate, checkpoint = run
    cli.fail_after_write = command
    with pytest.raises(SystemExit, match="FETCH FAILED"):
        migrate()
    assert stage not in load_json(checkpoint)["done"]
    writes_before_resume = list(cli.writes)
    cli.fail_after_write, cli.fail_fetch = None, False
    migrate("--resume")
    assert len(cli.writes) == 4
    assert cli.writes[:len(writes_before_resume)] == writes_before_resume
    assert len(set(cli.writes)) == 4


def test_structure_mismatch_stops_before_writing(run):
    cli, migrate, checkpoint = run
    cli.target = cli.target.replace("正文", "另一份内容")
    with pytest.raises(SystemExit, match="structure mismatch"):
        migrate()
    assert not cli.writes
    assert not checkpoint.exists()


def test_skipped_media_plan_stops_without_partial_writes(run):
    cli, migrate, checkpoint = run
    cli.target = TARGET.replace('<p id="blank"/>', '')
    with pytest.raises(SystemExit, match="unresolved skips"):
        migrate("--skip-special", "--allow-warnings")
    assert load_json(checkpoint)["done"] == ["fetch"]
    assert not cli.writes


def test_special_cleanup_planning_failure_blocks_stage(run):
    cli, migrate, checkpoint = run
    cli.target = TARGET.replace(' id="text"', '')
    with pytest.raises(SystemExit, match="special tag has no supported block"):
        migrate()
    assert load_json(checkpoint)["done"] == ["fetch"]
    assert not cli.writes


@pytest.mark.parametrize("planner_fails", [False, True])
def test_cleanup_planning_failure_blocks_stage(run, monkeypatch, planner_fails):
    cli, migrate, checkpoint = run

    def cleanup(*args):
        if planner_fails:
            raise ValueError("bad cleanup plan")
        return {"delete": [{"p_id": "blank"}], "move": [], "problems": ["unresolved"]}

    monkeypatch.setattr(run_migration, "cleanup_plan", cleanup)
    with pytest.raises(SystemExit, match="cleanup"):
        migrate()
    assert load_json(checkpoint)["done"] == ["fetch", "special", "media"]
    assert all(command != "block_delete" for command, _ in cli.writes)


def test_checkpoint_checks_urls_and_source_fingerprint(run):
    cli, migrate, checkpoint = run
    migrate("--stages", "fetch")
    with pytest.raises(SystemExit, match="different migration"):
        migrate("--resume", tgt="another-target")
    cli.source = SOURCE.replace('width="10"', 'width="11"')
    with pytest.raises(SystemExit, match="source changed"):
        migrate("--resume")
    assert not cli.writes
    assert load_json(checkpoint)["done"] == ["fetch"]


def test_stable_fetch_rejects_equal_length_different_content(monkeypatch):
    replies = iter([("<p>foo</p>", 1), ("<p>bar</p>", 1)])
    calls = []

    def cli(cmd, **kwargs):
        calls.append(cmd)
        content, revision = next(replies)
        return FakeLark.reply({"ok": True, "data": {"document": {
            "document_id": "one", "revision_id": revision, "content": content}}})

    monkeypatch.setattr(subprocess, "run", cli)
    with pytest.raises(SystemExit, match="snapshots differ"):
        fetch_doc.fetch("x", stable=True, retries=1)
    assert len(calls) == 2


def test_fetch_permission_error_stops_without_retry(monkeypatch):
    calls = []

    def cli(cmd, **kwargs):
        calls.append(cmd)
        return FakeLark.reply({"ok": False, "error": {"code": 4030004}}, 1)

    monkeypatch.setattr(subprocess, "run", cli)
    with pytest.raises(SystemExit, match="permission"):
        fetch_doc.fetch("x", stable=True, retries=5)
    assert len(calls) == 1


def test_transient_read_can_retry_but_authorization_stops(monkeypatch):
    replies = iter([
        subprocess.CompletedProcess([], 1, stdout="diagnostic", stderr="connection reset"),
        subprocess.CompletedProcess([], 1, stdout="diagnostic",
                                    stderr=json.dumps({"ok": False, "error": {
                                        "type": "authorization", "subtype": "missing_scope"}})),
    ])
    waits = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: next(replies))
    monkeypatch.setattr(fetch_doc.time, "sleep", waits.append)
    with pytest.raises(SystemExit, match="permission"):
        fetch_doc.fetch("x", retries=5, interval=1)
    assert waits == [1]
