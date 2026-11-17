"""Atomic local journals and CLI error classification."""
import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager

PLAN_VERSION = 2


def load_json(path):
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def fingerprint(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def bind_plan(plan, target, source=None):
    bound = dict(plan, target_id=target.get("document_id"),
                 target_revision=target.get("revision_id"), plan_version=PLAN_VERSION)
    if source is not None:
        bound.update(source_id=source.get("document_id"), source_hash=fingerprint(source["content"]))
    return bound


def write_json(path, value):
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(path)),
                                     mode="w", encoding="utf-8", delete=False) as file:
        temp = file.name
        try:
            json.dump(value, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


@contextmanager
def exclusive_lock(path):
    with open(path, "a", encoding="utf-8") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"another process owns {path}")
        yield


def cli_env(brand):
    return dict(os.environ, LARKSUITE_CLI_BRAND=brand)


def cli_payload(process):
    """Errors are emitted on stderr. Keep plain text for fallback diagnostics."""
    streams = ((process.stderr, process.stdout) if process.returncode
               else (process.stdout, process.stderr))
    for output in streams:
        try:
            payload = json.loads(output)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and isinstance(payload.get("ok"), bool):
            return payload, output
    return {}, next((stream for stream in streams if stream), "")


def error_category(payload, output):
    error = payload.get("error") or {}
    if not isinstance(error, dict):
        error = {}
    message = str(error.get("message", ""))
    status = str(error.get("http_status") or error.get("status") or error.get("status_code") or "")
    code = str(error.get("code", ""))
    kind = error.get("type")
    detail = f"{message} {output}".lower()
    if code in ("99991400", "429") or status == "429" or "too many requests" in detail:
        return "rate_limit"
    if (kind in ("authentication", "authorization") or code in ("401", "403", "4030004", "99991679")
            or status in ("401", "403") or re.search(
            r"no permission|permission denied|unauthorized|forbidden|not authenticated", detail)):
        return "permission"
    if (kind in ("validation", "usage") or code in ("400", "404", "422")
            or status in ("400", "404", "422") or re.search(
            r"invalid (parameter|argument)|unknown (flag|command)|missing required", detail)):
        return "parameter"
    if status in ("500", "502", "503", "504") or code in ("500", "502", "503", "504") or re.search(
            r"timeout|timed out|connection reset|connection refused|unexpected eof|temporary failure|network", detail):
        return "transient"
    return "unknown"
