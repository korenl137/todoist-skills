#!/usr/bin/env python3
"""Print the open Todoist tasks for a plan in one read-only pass through td.

Tasks that can move come in full with their comments. Tasks set aside by the data
alone (held label, group heading, later date) come as one line, unless a date on
them falls within three days.
"""
import json
import os
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

# Other hold labels are not recognized; those tasks print in full and the reader judges.
HOLD = {"waiting", "on-hold"}


def td(*args):
    out = subprocess.run(["td", *args, "--json"], capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise RuntimeError(f"td {' '.join(args)}: {out.stderr.strip() or out.stdout.strip()}")
    data = json.loads(out.stdout)
    return data["results"] if isinstance(data, dict) and "results" in data else data


def day(field):
    return ((field or {}).get("date") or "")[:10]


def aside(task, parents, prefix, today):
    """Return why the data alone sets a task aside, or "" when it needs reading."""
    in_days = lambda n: (date.fromisoformat(today) + timedelta(days=n)).isoformat()
    due, dates = day(task.get("due")), [d for d in (day(task.get("due")), day(task.get("deadline"))) if d]
    if (task.get("due") or {}).get("isRecurring") and due > today:
        return "RECURRING LATER"
    if dates and min(dates) <= in_days(3):
        return ""
    if task.get("isUncompletable") or (task["content"].startswith(prefix) and task["id"] not in parents):
        return "HEADING"
    if HOLD & set(task["labels"]):
        return "HELD"
    if dates and min(dates) > in_days(30):
        return "AFTER 30 DAYS"
    return ""


def settings():
    path = Path(os.environ.get("TODOIST_SKILLS_CONFIG")
                or Path.home() / ".config/todoist-skills/config.toml").expanduser()
    if not path.exists():
        return {}, "none found"
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")), "read"
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        return {}, f"INVALID ({exc})"


def comments(task):
    try:
        found = td("comment", "list", "id:" + task["id"], "--all")
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        return [f"COMMENTS NOT READ: {exc}"]
    return [f"[comment {c['postedAt'][:10]}] {c['content']}"
            + (f" (file: {c['fileAttachment'].get('fileName')})" if c.get("fileAttachment") else "")
            for c in sorted(found, key=lambda c: c["postedAt"])]


def heading(task, parents, projects):
    due = task.get("due") or {}
    parts = [f"[{task['content']}](https://app.todoist.com/app/task/{task['id']})",
             task["id"] in parents and "PARENT, has open children",
             projects.get(task["projectId"]), f"p{5 - task['priority']}",
             due.get("date") and f"due {due['date']}" + (f" ({due['string']})" if due.get("isRecurring") else ""),
             task.get("deadline") and "deadline " + day(task["deadline"]),
             task["labels"] and "labels " + ",".join(task["labels"]),
             task.get("parentId") and "child of " + task["parentId"]]
    return " | ".join(p for p in parts if p)


def main():
    today = date.today().isoformat()
    cfg, state = settings()
    labels = cfg.get("labels", {})
    prefix = cfg.get("grouping", {}).get("header_prefix") or "* "
    with ThreadPoolExecutor(24) as pool:
        projects_job = pool.submit(td, "project", "list", "--all")
        tasks = td("task", "list", "--all")
        total = len(tasks)
        if any(t.get("responsibleUid") for t in tasks):
            me = td("auth", "status")["id"]
            tasks = [t for t in tasks if t.get("responsibleUid") in (None, me)]
        parents = {t.get("parentId") for t in tasks}
        why = {t["id"]: aside(t, parents, prefix, today) for t in tasks}
        full = [t for t in tasks if not why[t["id"]]]
        notes = list(pool.map(comments, full))
        projects = {p["id"]: p["name"] for p in projects_job.result()}

    print(f"today {today} {date.today():%A} | open {total} | assigned to others, left out {total - len(tasks)}"
          f" | settings {state} | backend {cfg.get('backend', 'unset')}")
    for name, meaning in {**labels.get("allowed", {}), **labels.get("projects", {})}.items():
        print(f"label {name}: {meaning}")
    for reason in ("HELD", "HEADING", "AFTER 30 DAYS", "RECURRING LATER"):
        rows = [t for t in tasks if why[t["id"]] == reason]
        print(f"\n## {reason} ({len(rows)}), one line each")
        for t in rows:
            print(heading(t, parents, projects))
    print(f"\n## To sort, full text ({len(full)})")
    for t, note in zip(full, notes):
        print("\n### " + heading(t, parents, projects))
        print("\n".join([l for l in t["description"].splitlines() if l.strip()] + note))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"collect: {exc}")
