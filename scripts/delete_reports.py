"""Delete everything the server keeps about one repository.

For the operator, when somebody asks for it. A visitor can delete only their
own scans. Run it in the worker, because the downloads are on its disk:

    docker compose ... exec worker python -m scripts.delete_reports <link or address>

It lists what it finds. Add --yes to delete it. It takes all reports of the
repository, because its download and its cached results belong to all of them.
Backups are not touched. See "Delete a report on request" in DEPLOYMENT.md.
"""

import argparse
import re
import sqlite3
import sys
from pathlib import Path

from backend.app import disk_guard, paths
from backend.app.api_guard import allowed_git_hosts, validate_repo_url
from backend.app.services import cache_manager, incremental, scan_manager

# The whole target, because a repository can have such a number in its name.
_REPORT = re.compile(
    r"(?:(?:https?://(?P<host>[^/]+))?/r/)?(?P<id>[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?")

_ORIGIN = re.compile(r"^\s*url = (\S+)", re.MULTILINE)


def find_repository(target: str) -> str:
    """The address of a repository, from itself or from the link of a report."""
    report = _REPORT.fullmatch(target.strip().lower())
    if report is None or report["host"] in allowed_git_hosts():
        return validate_repo_url(target)
    repository = scan_manager.repository_of(report["id"])
    if repository is None:
        raise ValueError("There is no such report. Use the address of the repository, "
                         "so that its download is deleted too.")
    return repository


def main(arguments=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target", help="link of a report, or address of a repository")
    parser.add_argument("--yes", action="store_true", help="delete, and not only list")
    options = parser.parse_args(arguments)

    try:
        repository = find_repository(options.target)
        reports = scan_manager.scans_of(repository)
        # A host ignores case in an address, and a download is stored under the
        # address as it was typed.
        spellings = {repository, *(report["repo"] for report in reports),
                     *(address for address in _downloaded()
                       if address.lower() == repository.lower())}
        downloads = [name for name in spellings if _has_download(name)]

        _say(f"Repository: {repository}")
        for report in reports:
            _say(f"  report {report['scan_id']}, {report['status']}, {report['created_at']}")
        _say(f"Reports: {len(reports)}. Downloads and earlier results: {len(downloads)}.")
        if not options.yes:
            _say("Nothing is deleted yet. Add --yes to delete.")
            return 0

        scan_manager.erase_repository(repository)
        for name in downloads:
            disk_guard.evict_one(str(paths.clone_dir()), incremental.CACHE_DIR,
                                 incremental.repo_key(name))
        # Cached results have no repository in their name, so all of them go. The
        # next scans make them again.
        cached = disk_guard.evict_files(cache_manager.CACHE_DIR, max_mb=0)
        left = [name for name in downloads if _has_download(name)]
    except (ValueError, scan_manager.ScanNotFinished) as error:
        _say(f"Nothing is deleted. {error}")
        return 1
    except (sqlite3.Error, OSError) as error:
        _say(f"Not everything is deleted: {error}. Run the command again.")
        return 1

    _say(f"Deleted, with {cached} cached results of all repositories.")
    if left:
        _say("A download could not be deleted. Run the command again.")
        return 1
    return 0


def _downloaded() -> list:
    """The address of every download. It stays when a visitor deletes a scan."""
    return [found.group(1) for config in paths.clone_dir().glob("*/.git/config")
            if (found := _ORIGIN.search(config.read_text(encoding="utf-8", errors="replace")))]


def _has_download(repository: str) -> bool:
    key = incremental.repo_key(repository)
    return (paths.clone_dir() / key).exists() or (
        Path(incremental.CACHE_DIR) / f"{key}.json").exists()


def _say(line: str) -> None:
    sys.stdout.write(line + "\n")


if __name__ == "__main__":
    sys.exit(main())
