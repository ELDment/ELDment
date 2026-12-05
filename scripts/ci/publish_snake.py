"""Publish contribution SVGs and append one JSON log entry per workflow attempt."""

import json
import os
import re
import shutil
import subprocess
from contextlib import chdir
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

MAIN = "refs/heads/main"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
GENERATOR = "contribution-snake"
BEIJING = ZoneInfo("Asia/Shanghai")
SVG_PATHS = ("public/snake/light.svg", "public/snake/dark.svg")
LOG_DIR = Path("public/logs")


def git(*args):
    return subprocess.check_output(["git", *args], encoding="utf-8").strip()


def run_record():
    repo = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["GITHUB_RUN_ID"]
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    endpoint = f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}"
    run = json.loads(subprocess.check_output(["gh", "api", endpoint]))
    created = datetime.fromisoformat(run["created_at"]).astimezone(BEIJING)
    started = datetime.fromisoformat(run["run_started_at"]).astimezone(BEIJING)
    record = {
        "triggered_at": created.isoformat(),
        "attempt_started_at": started.isoformat(),
        "run_id": run["id"],
        "attempt": run["run_attempt"],
        "event": run["event"],
        "actor": run["triggering_actor"]["login"],
        "ref": os.environ["GITHUB_REF"],
        "sha": run["head_sha"],
        "url": run["html_url"],
        "render": os.environ["RENDER_OUTCOME"],
        "upload": os.environ["UPLOAD_OUTCOME"],
    }
    year = created.year if record["attempt"] == 1 else started.year
    return LOG_DIR / f"{year}.log", record


def already_recorded(log_file, record):
    if not log_file.exists():
        return False
    with log_file.open(encoding="utf-8") as entries:
        for line in entries:
            entry = json.loads(line)
            if (entry["run_id"], entry["attempt"]) == (
                record["run_id"],
                record["attempt"],
            ):
                return True
    return False


def stage_svgs(record, render_root):
    if (
        record["ref"] != MAIN
        or record["render"] != "success"
        or record["upload"] != "success"
    ):
        return []
    for target in SVG_PATHS:
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(render_root / path, path)
    git("add", "--", *SVG_PATHS)
    return git("diff", "--cached", "--name-only", "--", *SVG_PATHS).splitlines()


def can_amend():
    metadata = git(
        "log", "-1", "--format=%ae%n%ce%n%(trailers:key=Generated-by,valueonly)"
    )
    if metadata.splitlines() != [BOT_EMAIL, BOT_EMAIL, GENERATOR]:
        return False
    if len(git("log", "-1", "--format=%P").split()) != 1:
        return False
    changed = git("diff", "--no-renames", "--name-only", "HEAD^", "HEAD").splitlines()
    log_pattern = re.escape(LOG_DIR.as_posix()) + r"/[0-9]{4}\.log"
    return all(path in SVG_PATHS or re.fullmatch(log_pattern, path) for path in changed)


def publish(log_file, record, render_root):
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", BOT_EMAIL)
    for retry in range(3):
        git("fetch", "--depth=2", "origin", MAIN)
        base = git("rev-parse", "FETCH_HEAD")
        git("switch", "--detach", base)
        if already_recorded(log_file, record):
            return

        record["changed_svgs"] = stage_svgs(record, render_root)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8", newline="\r\n") as entries:
            entries.write(json.dumps(record, ensure_ascii=False) + "\n")
        git("add", "--", log_file)

        amend = ["--amend", "--reset-author", "--allow-empty"] if can_amend() else []
        timestamp = datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M")
        if record["changed_svgs"]:
            subject = "ci: 生成最新贡献图"
            body = f"生成时间：{timestamp}（北京时间）"
        else:
            subject = "ci: 记录贡献图运行结果"
            body = f"记录时间：{timestamp}（北京时间）"
        git(
            "commit",
            *amend,
            "-m",
            subject,
            "-m",
            body,
            "--trailer",
            f"Generated-by: {GENERATOR}",
        )
        try:
            git("push", f"--force-with-lease={MAIN}:{base}", "origin", f"HEAD:{MAIN}")
            return
        except subprocess.CalledProcessError:
            # Replay on the new tip only when another writer advanced main.
            if (
                retry == 2
                or git("ls-remote", "--exit-code", "origin", MAIN).split()[0] == base
            ):
                raise


def main():
    log_file, record = run_record()
    render_root = Path.cwd()
    # Keep rendered SVGs in place while publication checks out the latest main.
    with TemporaryDirectory() as temp:
        checkout = Path(temp) / "publish"
        git("worktree", "add", "--detach", checkout, "HEAD")
        try:
            with chdir(checkout):
                publish(log_file, record, render_root)
        finally:
            git("worktree", "remove", "--force", checkout)


if __name__ == "__main__":
    main()
