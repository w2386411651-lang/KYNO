from __future__ import annotations

import json
import os
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from il18_screen.af3_remote import AF3_DOWNLOAD_SIZE_RULES
from il18_screen.boltz_remote import BOLTZ_DOWNLOAD_SIZE_RULES
from il18_screen.server_projects import (
    ServerProject,
    filter_server_projects,
    scan_server_projects,
    server_project_elapsed_seconds,
)


class _LocalScanSession:
    def run(self, command: str, *, timeout: float | None = None) -> SimpleNamespace:
        arguments = shlex.split(command)
        completed = subprocess.run(
            [sys.executable, *arguments[1:]],
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout,
        )
        return SimpleNamespace(
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )


def test_shared_project_filter_sorts_by_newest_submission_before_pagination() -> None:
    projects = [
        ServerProject(
            job_id="old",
            status="completed",
            remote_job_dir="/srv/jobs/old",
            submitted_at="2026-08-25T10:00:00+08:00",
        ),
        ServerProject(
            job_id="new",
            status="completed",
            remote_job_dir="/srv/jobs/new",
            submitted_at="2026-08-26T10:00:00+08:00",
        ),
        ServerProject(
            job_id="middle",
            status="completed",
            remote_job_dir="/srv/jobs/middle",
            submitted_at="2026-08-25T18:00:00+08:00",
        ),
    ]

    visible, total, pages = filter_server_projects(projects, page=1, page_size=2)

    assert [project.job_id for project in visible] == ["new", "middle"]
    assert total == 3
    assert pages == 2


def test_unmanaged_server_directory_is_not_reported_as_a_live_task(
    tmp_path: Path,
) -> None:
    job = tmp_path / "jobs" / "orphaned_direct_job"
    job.mkdir(parents=True)
    (job / "job.json").write_text(
        json.dumps(
            {
                "status": "running",
                "scheduler": "direct",
                "scheduler_id": "999999999",
                "submitted_at": "2026-08-20T10:00:00+08:00",
            }
        ),
        encoding="utf-8",
    )

    project = scan_server_projects(
        _LocalScanSession(),
        jobs_root=str(tmp_path / "jobs"),
        model_globs=("output/**/*.cif",),
        input_globs=("input/**/*.json",),
        log_paths=("logs/af3.log",),
    )[0]

    assert project.status == "orphaned"
    assert server_project_elapsed_seconds(project) is not None


def test_server_projects_keep_submission_date_order_when_active_files_change(
    tmp_path: Path,
) -> None:
    jobs_root = tmp_path / "jobs"
    newer = jobs_root / "newer_submission"
    older = jobs_root / "older_submission"

    for job, submitted_at in (
        (newer, "2026-08-11T10:00:00+08:00"),
        (older, "2026-08-10T10:00:00+08:00"),
    ):
        (job / "input").mkdir(parents=True)
        (job / "job.json").write_text(
            json.dumps({"submitted_at": submitted_at}),
            encoding="utf-8",
        )
        (job / "input" / f"{job.name}.json").write_text("[]", encoding="utf-8")

    # Simulate an older active task writing a fresh log after the newer task
    # was submitted. The project list must not jump merely because its mtime changed.
    old_log = older / "logs" / "af3.log"
    old_log.parent.mkdir()
    old_log.write_text("still running", encoding="utf-8")
    os.utime(old_log, (2_000_000_000, 2_000_000_000))

    projects = scan_server_projects(
        _LocalScanSession(),
        jobs_root=str(jobs_root),
        model_globs=("output/**/*.cif",),
        input_globs=("input/**/*.json",),
        log_paths=("logs/af3.log",),
    )

    assert [project.job_id for project in projects] == [
        "newer_submission",
        "older_submission",
    ]


def test_af3_project_scan_prefers_readable_queue_state_over_stale_markers(
    tmp_path: Path,
) -> None:
    jobs_root = tmp_path / "jobs"
    job = jobs_root / "held_project"
    (job / "input").mkdir(parents=True)
    (job / "input" / "batch.json").write_text("[]", encoding="utf-8")
    (job / "RUNNING").touch()

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    database = state_dir / "queue.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE af3_projects (
                id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE af3_work_units (
                project_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                item_count INTEGER NOT NULL
            );
            INSERT INTO af3_projects(id, job_id, status, created_at)
            VALUES (1, 'held_project', 'pending', '2026-08-11T08:00:00+00:00');
            INSERT INTO af3_work_units(project_id, status, item_count)
            VALUES (1, 'completed', 7), (1, 'pending', 3);
            """
        )

    project = scan_server_projects(
        _LocalScanSession(),
        jobs_root=str(jobs_root),
        model_globs=("output/**/*.cif",),
        input_globs=("input/**/*.json",),
        log_paths=("logs/af3.log",),
    )[0]

    assert project.status == "pending"
    assert project.progress_percent == 70
    assert project.submitted_at == "2026-08-11T08:00:00+00:00"


def test_af3_project_scan_returns_all_download_mode_sizes_in_one_sync(
    tmp_path: Path,
) -> None:
    job = tmp_path / "jobs" / "batch_001"
    files = {
        "input/batch.json": b"i" * 11,
        "output/candidate/top_model.cif": b"m" * 13,
        "output/candidate/other.cif": b"c" * 17,
        "output/candidate/top_summary_confidences.json": b"s" * 19,
        "output/candidate/top_confidences.json": b"f" * 23,
        "output/candidate/ranking_scores.csv": b"r" * 29,
        "output/candidate/seed-1_sample-0/sample_model.cif": b"a" * 47,
        "output/candidate/seed-1_sample-0/sample_summary_confidences.json": b"b" * 53,
        "output/candidate/seed-1_sample-0/sample_confidences.json": b"q" * 59,
        "output/COMMIT.json": b"k" * 31,
        "output/candidate/top_data.json": b"d" * 37,
        "logs/af3.log": b"l" * 41,
        "tmp/previous_download.tar.gz": b"t" * 43,
        "cache/recomputable.bin": b"x" * 47,
    }
    for relative, content in files.items():
        path = job / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    project = scan_server_projects(
        _LocalScanSession(),
        jobs_root=str(tmp_path / "jobs"),
        model_globs=("output/**/*.cif",),
        input_globs=("input/**/*.json",),
        log_paths=("logs/af3.log",),
        download_size_rules=AF3_DOWNLOAD_SIZE_RULES,
    )[0]

    assert project.download_complete_bytes == 339
    assert project.download_balanced_bytes == 243
    assert project.download_minimal_bytes == 103
    assert project.download_logs_bytes == 41


def test_boltz_project_scan_returns_all_download_mode_sizes_in_one_sync(
    tmp_path: Path,
) -> None:
    job = tmp_path / "jobs" / "batch_001"
    files = {
        "input/batch.yaml": b"i" * 11,
        "output/boltz_results_batch/predictions/a/a_model_0.cif": b"a" * 13,
        "output/boltz_results_batch/predictions/a/a_model_1.cif": b"b" * 17,
        "output/boltz_results_batch/predictions/a/confidence_a_model_0.json": b"c" * 19,
        "output/boltz_results_batch/predictions/a/confidence_a_model_1.json": b"d" * 23,
        "output/boltz_results_batch/predictions/a/pae_a_model_0.npz": b"e" * 29,
        "output/boltz_results_batch/recycling/cache.bin": b"f" * 31,
        "logs/boltz.log": b"l" * 37,
    }
    for relative, content in files.items():
        path = job / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    project = scan_server_projects(
        _LocalScanSession(),
        jobs_root=str(tmp_path / "jobs"),
        model_globs=("output/**/*_model_*.cif",),
        input_globs=("input/**/*.yaml",),
        log_paths=("logs/boltz.log",),
        download_size_rules=BOLTZ_DOWNLOAD_SIZE_RULES,
    )[0]

    assert project.download_complete_bytes == 143
    assert project.download_balanced_bytes == 112
    assert project.download_minimal_bytes == 43
    assert project.download_logs_bytes == 37


def test_active_server_project_reuses_cached_recursive_statistics(tmp_path: Path) -> None:
    jobs_root = tmp_path / "jobs"
    job = jobs_root / "batch_001"
    model = job / "output" / "candidate_model_0.cif"
    input_file = job / "input" / "batch_001.json"
    model.parent.mkdir(parents=True)
    input_file.parent.mkdir(parents=True)
    model.write_text("first", encoding="utf-8")
    input_file.write_text("[]", encoding="utf-8")

    def scan(ttl_seconds: int) -> object:
        return scan_server_projects(
            _LocalScanSession(),
            jobs_root=str(jobs_root),
            model_globs=("output/**/*_model_*.cif",),
            input_globs=("input/**/*.json",),
            log_paths=("logs/af3.log",),
            active_stats_ttl_seconds=ttl_seconds,
        )[0]

    first = scan(60)
    cache_path = job / ".kyno_project_index.json"
    assert cache_path.is_file()

    model.write_text("first plus data written after the cached scan", encoding="utf-8")
    second = scan(60)
    assert second.size_bytes == first.size_bytes

    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["stats_scanned_at_epoch"] = 0
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    refreshed = scan(10)
    assert refreshed.size_bytes > first.size_bytes
    assert refreshed.model_count == 1
    assert refreshed.input_name == "batch_001.json"


def test_completed_project_retention_marker_invalidates_cached_download_sizes(
    tmp_path: Path,
) -> None:
    jobs_root = tmp_path / "jobs"
    job = jobs_root / "batch_001"
    model = job / "output" / "candidate_model_0.cif"
    input_file = job / "input" / "batch_001.json"
    completed = job / "COMPLETED"
    model.parent.mkdir(parents=True)
    input_file.parent.mkdir(parents=True)
    model.write_bytes(b"m" * 4096)
    input_file.write_text("[]", encoding="utf-8")
    completed.touch()

    def scan() -> object:
        return scan_server_projects(
            _LocalScanSession(),
            jobs_root=str(jobs_root),
            model_globs=("output/**/*_model_*.cif",),
            input_globs=("input/**/*.json",),
            log_paths=("logs/af3.log",),
            download_size_rules=AF3_DOWNLOAD_SIZE_RULES,
        )[0]

    before = scan()
    terminal_mtime = completed.stat().st_mtime
    model.unlink()
    (job / ".kyno_retention.json").write_text(
        '{"result_mode":"minimal"}',
        encoding="utf-8",
    )

    after = scan()

    assert completed.stat().st_mtime == terminal_mtime
    assert after.model_count == 0
    assert after.size_bytes < before.size_bytes


def test_corrupt_project_statistics_are_rebuilt_without_losing_other_jobs(
    tmp_path: Path,
) -> None:
    jobs_root = tmp_path / "jobs"
    for name in ("valid", "damaged"):
        model = jobs_root / name / "output" / "model.cif"
        model.parent.mkdir(parents=True)
        model.write_text("data_model", encoding="utf-8")
        (jobs_root / name / "COMPLETED").touch()

    def scan() -> list[ServerProject]:
        return scan_server_projects(
            _LocalScanSession(), jobs_root=str(jobs_root),
            model_globs=("output/**/*.cif",), input_globs=("input/**/*.json",),
            log_paths=(),
        )

    before = scan()
    cache_path = jobs_root / "damaged" / ".kyno_project_index.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["model_count"] = "broken"
    cache_path.write_text(json.dumps(cache), encoding="utf-8")

    after = scan()

    assert {row.job_id: row.model_count for row in after} == {
        row.job_id: row.model_count for row in before
    }
    assert json.loads(cache_path.read_text(encoding="utf-8"))["model_count"] == 1


def test_cold_project_scan_visits_each_directory_once_for_all_patterns(tmp_path: Path) -> None:
    jobs_root = tmp_path / "jobs"
    job = jobs_root / "large_batch"
    for index in range(12):
        sample = job / "output" / f"candidate_{index}" / "seed-1_sample-0"
        sample.mkdir(parents=True)
        (sample / "sample_model.cif").write_text("data_model", encoding="utf-8")
    (job / "input").mkdir()
    (job / "input" / "batch.json").write_text("[]", encoding="utf-8")
    (job / "output" / "top_model.cif").write_text("data_model", encoding="utf-8")
    directory_count = 1 + sum(path.is_dir() for path in jobs_root.rglob("*"))

    class CountingSession(_LocalScanSession):
        scanned_directories = 0

        def run(self, command: str, *, timeout: float | None = None) -> SimpleNamespace:
            arguments = shlex.split(command)
            instrumented_script = (
                "import sys\nscan_events=[]\n"
                "sys.addaudithook(lambda event, args: "
                "scan_events.append(args) if event == 'os.scandir' else None)\n"
                + arguments[2]
                + "\nprint(len(scan_events), file=sys.stderr)\n"
            )
            completed = subprocess.run(
                [sys.executable, "-c", instrumented_script, *arguments[3:]],
                capture_output=True, check=False, text=True, timeout=timeout,
            )
            if completed.returncode == 0:
                self.scanned_directories = int(completed.stderr.strip())
            return SimpleNamespace(
                exit_code=completed.returncode, stdout=completed.stdout, stderr=completed.stderr,
            )

    session = CountingSession()
    projects = scan_server_projects(
        session, jobs_root=str(jobs_root),
        model_globs=("output/**/*_model.cif", "output/**/*_model_*.cif",
                     "output/**/*.cif", "output/**/*.zip"),
        input_globs=("input/**/*.json",), log_paths=(),
        download_size_rules=AF3_DOWNLOAD_SIZE_RULES,
    )

    assert projects[0].model_count == 13
    assert projects[0].input_name == "batch.json"
    assert session.scanned_directories <= directory_count


@pytest.mark.parametrize("progress, expected", [("unknown", None), (45.9, 45), ("40", 40)])
def test_unknown_progress_does_not_discard_an_active_project(
    tmp_path: Path, progress: object, expected: int | None,
) -> None:
    job = tmp_path / "jobs" / "active"
    job.mkdir(parents=True)
    (job / "queue_status.json").write_text(
        json.dumps({"status": "running", "progress_percent": progress}), encoding="utf-8",
    )

    projects = scan_server_projects(
        _LocalScanSession(), jobs_root=str(tmp_path / "jobs"),
        model_globs=("output/**/*.cif",), input_globs=(), log_paths=(),
    )

    assert len(projects) == 1
    assert projects[0].status == "running"
    assert projects[0].progress_percent == expected
