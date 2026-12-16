"""Run resource-group assessments in resumable batches using the Cloud Shell launcher."""

import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parent
HEADERS = ("subscription_id", "resource_group")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_groups(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or not set(HEADERS).issubset(reader.fieldnames):
            raise ValueError("Resolved CSV must contain subscription_id and resource_group headers.")
        groups, seen = [], set()
        for line, row in enumerate(reader, 2):
            if None in row:
                raise ValueError(f"CSV line {line}: unexpected extra columns.")
            try:
                subscription = str(UUID((row.get("subscription_id") or "").strip()))
            except ValueError as error:
                raise ValueError(f"CSV line {line}: invalid subscription ID.") from error
            group = (row.get("resource_group") or "").strip()
            if not group or group.upper().startswith("REPLACE_WITH_"):
                raise ValueError(f"CSV line {line}: invalid resource group.")
            identity = (subscription, group.casefold())
            if identity in seen:
                raise ValueError(f"CSV line {line}: duplicate subscription and resource group.")
            seen.add(identity)
            groups.append({"subscription_id": subscription, "resource_group": group})
    if not groups:
        raise ValueError("Resolved CSV contains no resource groups.")
    return groups


@contextmanager
def workspace_lock(root):
    with (root / ".batch-run.lock").open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("Another batch process is using this workspace.") from error
        try:
            yield lock.fileno()
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def create_run(groups_path, size, days, root=ROOT):
    groups = read_groups(groups_path)
    runs = root / "batch_runs"
    runs.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=runs))
    batches = []
    for offset in range(0, len(groups), size):
        name = f"batch-{offset // size + 1:03}"
        path = run / f"{name}.csv"
        with path.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=HEADERS)
            writer.writeheader()
            writer.writerows(groups[offset:offset + size])
        batches.append({"name": name, "sha256": digest(path)})
    config = {"version": 1, "days": days, "batch_size": size, "batches": batches}
    with (run / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(config, stream, indent=2)
    return run


def run_batches(run, root=ROOT, lock_fd=None):
    with (run / "manifest.json").open(encoding="utf-8") as stream:
        config = json.load(stream)
    if config.get("version") != 1 or not config.get("batches"):
        raise ValueError("Invalid batch manifest.")
    for batch in config["batches"]:
        name = batch["name"]
        if not name.startswith("batch-") or not name[6:].isdigit():
            raise ValueError("Invalid batch name in manifest.")
        batch_file = run / f"{name}.csv"
        if digest(batch_file) != batch["sha256"]:
            raise ValueError(f"{name} input changed; create a new batch run instead.")
        marker = run / f"{name}.completed.json"
        if marker.exists():
            with marker.open(encoding="utf-8") as stream:
                complete = json.load(stream)
            workbook = run / complete["workbook"]
            snapshot = workbook.with_suffix(".evidence.json")
            if not workbook.is_file() or not snapshot.is_file():
                raise ValueError(f"{name} was marked complete but its output is missing; investigate before resuming.")
            print(f"Skipping completed {name}: {workbook}", flush=True)
            continue
        output = run / f"{name}-{uuid4().hex}.xlsx"
        print(f"Running {name} ({batch_file})", flush=True)
        command = [
            "bash", str(root / "run_cloud_shell.sh"), "--groups", str(batch_file),
            "--days", str(config["days"]), "--output", str(output),
        ]
        if lock_fd is not None and os.name != "nt":
            result = subprocess.run(command, cwd=root, check=False, pass_fds=(lock_fd,))
        else:
            result = subprocess.run(command, cwd=root, check=False)
        if result.returncode:
            print(f"ERROR: {name} failed (exit {result.returncode}); fix the issue and resume.", file=sys.stderr)
            return result.returncode
        if not output.is_file() or not output.with_suffix(".evidence.json").is_file():
            raise ValueError(f"{name} returned success but its workbook or evidence JSON is missing.")
        temporary_marker = run / f".{name}-{uuid4().hex}.tmp"
        with temporary_marker.open("x", encoding="utf-8") as stream:
            json.dump({"workbook": output.name}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_marker, marker)
        print(f"Completed {name}: {output}", flush=True)
    print(f"All {len(config['batches'])} batches completed. Outputs: {run}", flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=Path, help="Verified resolved CSV (default: resource_groups.resolved.csv).")
    parser.add_argument("--batch-size", type=int, help="Groups per batch (default: 5).")
    parser.add_argument("--days", type=int, help="Lookback in days (default: 90).")
    parser.add_argument("--resume", type=Path, help="Resume a previously created batch run directory.")
    args = parser.parse_args(argv)
    if args.resume and any(value is not None for value in (args.groups, args.batch_size, args.days)):
        parser.error("--resume uses the original run settings; do not combine it with other options.")
    size = 5 if args.batch_size is None else args.batch_size
    days = 90 if args.days is None else args.days
    if size < 1 or not 1 <= days <= 90:
        parser.error("--batch-size must be positive and --days must be from 1 to 90.")
    try:
        with workspace_lock(ROOT) as lock_fd:
            run = args.resume.resolve() if args.resume else create_run(
                (args.groups or ROOT / "resource_groups.resolved.csv").resolve(), size, days
            )
            print(f"Batch run directory: {run}", flush=True)
            print(f"To resume: python3 run_batches.py --resume \"{run}\"", flush=True)
            return run_batches(run, lock_fd=lock_fd)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted; resume using the run directory above.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
