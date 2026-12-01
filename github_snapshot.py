"""Commit dated CSV snapshots of scraper output to a GitHub repo.

The Base44 app's code is exported to ritacsolutionsllc/oneclicksurplusfunds;
this adds a durable data snapshot alongside it. Only use a PRIVATE repo for
snapshots — surplus records contain owner names.

    python github_snapshot.py                                   # default CSV
    python github_snapshot.py --extra data/out/forms_catalog.csv
    python github_snapshot.py --message "weekly snapshot"

Requires git authentication for the target repo on this machine
(git credential manager or `gh auth login`).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_REPO = "ritacsolutionsllc/oneclicksurplusfunds"


def run(cmd: list[str], cwd: Path | None = None) -> str:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit(f"command failed: {' '.join(cmd)}\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()


def main() -> None:
    ap = argparse.ArgumentParser(description="Snapshot scraper CSVs to GitHub")
    ap.add_argument("--repo", default=DEFAULT_REPO,
                    help="owner/repo (must be private for surplus data)")
    ap.add_argument("--dest", default="data/snapshots",
                    help="folder inside the repo")
    ap.add_argument("--csv", default="data/out/surplus_records.csv")
    ap.add_argument("--extra", action="append", default=[],
                    help="additional files to include (repeatable)")
    ap.add_argument("--message", default="")
    ap.add_argument("--git-name", default="ritacsolutionsllc")
    ap.add_argument("--git-email",
                    default="ritacsolutionsllc@users.noreply.github.com")
    ap.add_argument("--dry-run", action="store_true",
                    help="verify inputs and print the plan; no clone/commit/push")
    args = ap.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    files: list[tuple[str, Path]] = [(Path(args.csv).stem, Path(args.csv))]
    files += [(Path(p).stem, Path(p)) for p in args.extra]
    missing = [str(p) for _, p in files if not p.exists()]
    if missing:
        sys.exit(f"Missing files (run the scraper / forms scraper first): "
                 f"{', '.join(missing)}")

    if args.dry_run:
        print(f"Would snapshot to {args.repo} -> {args.dest}/:")
        for _stem, path in files:
            print(f"  {args.dest}/{stamp}-{path.name}  ({path.stat().st_size} bytes)")
        return

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        run(["git", "clone", "--depth", "1",
             f"https://github.com/{args.repo}.git", str(work)])
        run(["git", "-C", str(work), "config", "user.name", args.git_name])
        run(["git", "-C", str(work), "config", "user.email", args.git_email])
        dest = work / args.dest
        dest.mkdir(parents=True, exist_ok=True)
        for _stem, path in files:
            shutil.copy2(path, dest / f"{stamp}-{path.name}")
        run(["git", "add", "-A"], cwd=work)
        commit = subprocess.run(
            ["git", "-C", str(work), "-c", "commit.gpgsign=false", "commit",
             "-m", args.message or f"Data snapshot {stamp}"],
            capture_output=True, text=True)
        if commit.returncode != 0:
            if "nothing to commit" in (commit.stdout + commit.stderr):
                print("Nothing new since the last snapshot.")
                return
            sys.exit(f"commit failed:\n{commit.stdout}\n{commit.stderr}")
        run(["git", "push"], cwd=work)
    print(f"Snapshot pushed to {args.repo} -> {args.dest}/{stamp}-*.csv")


if __name__ == "__main__":
    main()
