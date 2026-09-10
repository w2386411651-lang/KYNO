from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, cast

import pytest

from il18_screen.esmfold2_panel import (
    EsmFold2Panel,
    collect_esmfold2_request_files,
    filter_esmfold2_jobs,
    plan_esmfold2_submissions,
)
from il18_screen.esmfold2_remote import (
    EsmFold2Parameters,
    EsmFold2RemoteJob,
    EsmFold2ServerProfile,
)
from il18_screen.prediction_inputs import PredictionEntity, PredictionTask


class _Value:
    def __init__(self, value: str) -> None:
        self.value = value

    def get(self) -> str:
        return self.value

    def set(self, value: str) -> None:
        self.value = value


class _Service:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def submit_records(self, *_args: object, **kwargs: Any) -> EsmFold2RemoteJob:
        self.calls.append(kwargs)
        return cast(EsmFold2RemoteJob, object())

    def submit_request_file(
        self,
        _profile: EsmFold2ServerProfile,
        path: Path,
        **kwargs: Any,
    ) -> EsmFold2RemoteJob:
        self.calls.append({"request_file": path, **kwargs})
        return cast(EsmFold2RemoteJob, object())


def test_current_profile_preserves_directory_contract_and_service_paths() -> None:
    panel = cast(Any, object.__new__(EsmFold2Panel))
    panel.server_host = _Value("server")
    panel.server_port = _Value("22")
    panel.server_username = _Value("ubuntu")
    panel.server_authentication = _Value("ssh_key")
    panel.server_private_key = _Value("key")
    panel.server_password = _Value("")
    panel.server_workspace = _Value("")
    panel.server_directory_layout = _Value("canonical_v1")
    panel.server_target_slug = _Value("il13")
    panel.server_runtime_dir = "/srv/kyno/runtime/esmfold2-custom"
    panel.server_service_dir = "/srv/kyno/services/esmfold2-custom/current"

    profile = panel._current_profile()

    assert profile.resolved_workspace() == "/srv/kyno/projects/vhh/il13/esmfold2"
    assert profile.runtime_dir == "/srv/kyno/runtime/esmfold2-custom"
    assert profile.service_dir == "/srv/kyno/services/esmfold2-custom/current"

def test_generic_entity_input_submits_three_proteins_across_five_independent_seeds() -> None:
    panel = cast(Any, object.__new__(EsmFold2Panel))
    service = _Service()
    panel.service = service
    panel.entity_list = type(
        "Entities",
        (),
        {
            "entities": lambda _self: (
                PredictionEntity("protein", "ACDEFGHIKLMNPQRSTVWY"),
                PredictionEntity("protein", "PQRSTVWYACDEFGHIKLMN"),
                PredictionEntity("protein", "WYACDEFGHIKLMNPQRSTV"),
            )
        },
    )()
    panel.job_name = _Value("il13_vhh_complex")
    panel.model_label = _Value("Full")
    panel.num_loops = _Value("3")
    panel.num_sampling_steps = _Value("50")
    panel.num_diffusion_samples = _Value("1")
    panel.seed = _Value("0")
    panel.num_seeds = _Value("5")
    panel.lm_dropout = _Value("0.2")
    panel._current_profile = lambda: EsmFold2ServerProfile(  # type: ignore[method-assign]
        host="server",
        username="ubuntu",
        private_key_path="key",
    )
    panel._set_busy = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
    panel._background = lambda _event, callback: callback()  # type: ignore[method-assign]

    panel._submit()

    assert len(service.calls) == 5
    assert [call["parameters"].seed for call in service.calls] == [0, 1, 2, 3, 4]
    assert all(call["model"] == "full" for call in service.calls)
    assert all(call["parameters"].num_loops == 3 for call in service.calls)
    assert all(call["parameters"].num_sampling_steps == 50 for call in service.calls)
    assert all(call["parameters"].num_diffusion_samples == 1 for call in service.calls)
    assert all(call["parameters"].lm_dropout == 0.2 for call in service.calls)
    assert service.calls[0]["records"][0]["sequence"].count(":") == 2


def test_submission_plan_accepts_sixteen_physical_entities_and_rejects_seventeen() -> None:
    parameters = EsmFold2Parameters()
    accepted = PredictionTask(
        name="sixteen.chains",
        entities=(PredictionEntity("protein", "ACDEFGHIKLMNPQRSTVWY", copies=16),),
    )

    planned = plan_esmfold2_submissions(
        (accepted,),
        model="full",
        parameters=parameters,
        seed_count=5,
    )

    assert len(planned) == 5
    assert all("." not in submission.job_name for submission in planned)
    assert planned[0].records[0]["sequence"].count(":") == 15
    assert [submission.parameters.seed for submission in planned] == [0, 1, 2, 3, 4]

    rejected = PredictionTask(
        name="seventeen_chains",
        entities=(PredictionEntity("protein", "ACDEFGHIKLMNPQRSTVWY", copies=17),),
    )
    with pytest.raises(ValueError, match="1–16"):
        plan_esmfold2_submissions(
            (rejected,),
            model="full",
            parameters=parameters,
            seed_count=1,
        )


def test_batch_table_groups_all_tasks_into_one_job_per_seed(tmp_path: Path) -> None:
    batch_path = tmp_path / "batch.csv"
    batch_path.write_text(
        "rank,task_name,entity_1_order,entity_1_type,entity_1_copies,"
        "entity_1_value,entity_1_use_template,entity_2_order,entity_2_type,"
        "entity_2_copies,entity_2_value,entity_2_use_template\n"
        "1,complex_a,1,Protein,1,ACDEFGHIKLMNPQRSTVWY,true,"
        "2,Protein,1,PQRSTVWYACDEFGHIKLMN,true\n"
        "2,monomer_b,1,Protein,1,WYACDEFGHIKLMNPQRSTV,true,,,,,\n",
        encoding="utf-8",
    )
    panel = cast(Any, object.__new__(EsmFold2Panel))
    service = _Service()
    panel.service = service
    panel.batch_source = _Value(str(batch_path))
    panel.model_label = _Value("Full")
    panel.num_loops = _Value("3")
    panel.num_sampling_steps = _Value("50")
    panel.num_diffusion_samples = _Value("1")
    panel.seed = _Value("7")
    panel.num_seeds = _Value("2")
    panel.lm_dropout = _Value("0.3")
    panel._current_profile = lambda: EsmFold2ServerProfile(  # type: ignore[method-assign]
        host="server",
        username="ubuntu",
        private_key_path="key",
    )
    panel._set_busy = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
    panel._background = lambda _event, callback: callback()  # type: ignore[method-assign]

    panel._submit_batch()

    assert len(service.calls) == 2
    assert [call["parameters"].seed for call in service.calls] == [7, 8]
    assert all(len(call["records"]) == 2 for call in service.calls)
    assert [record["sequence"].count(":") for record in service.calls[0]["records"]] == [
        1,
        0,
    ]
    assert all(call["local_input"] == batch_path.resolve() for call in service.calls)


def test_1740_candidate_full_batch_plans_exactly_five_model_loads() -> None:
    tasks = tuple(
        PredictionTask(
            name=f"candidate_{index:04d}",
            entities=(
                PredictionEntity("protein", "ACDEFGHIKLMNPQRSTVWY"),
                PredictionEntity("protein", "PQRSTVWYACDEFGHIKLMN"),
            ),
        )
        for index in range(1, 1741)
    )

    planned = plan_esmfold2_submissions(
        tasks,
        model="full",
        parameters=EsmFold2Parameters(
            num_loops=3,
            num_sampling_steps=50,
            num_diffusion_samples=3,
            seed=0,
            lm_dropout=0.3,
        ),
        seed_count=5,
        batch_name="cd3e_20260902_mdb",
    )

    assert len(planned) == 5
    assert [submission.parameters.seed for submission in planned] == [0, 1, 2, 3, 4]
    assert all(len(submission.records) == 1740 for submission in planned)
    assert sum(len(submission.records) for submission in planned) == 8700


def test_existing_request_folder_submits_only_top_level_json_in_name_order(
    tmp_path: Path,
) -> None:
    (tmp_path / "b.json").write_text("{}", encoding="utf-8")
    (tmp_path / "a.json").write_text("{}", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "ignored.json").write_text("{}", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("{}", encoding="utf-8")

    assert [path.name for path in collect_esmfold2_request_files(tmp_path)] == [
        "a.json",
        "b.json",
    ]

    panel = cast(Any, object.__new__(EsmFold2Panel))
    service = _Service()
    panel.service = service
    panel.existing_request_source = _Value(str(tmp_path))
    panel._current_profile = lambda: EsmFold2ServerProfile(  # type: ignore[method-assign]
        host="server",
        username="ubuntu",
        private_key_path="key",
    )
    panel._set_busy = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
    panel._background = lambda _event, callback: callback()  # type: ignore[method-assign]

    panel._submit_existing_requests()

    assert [call["request_file"].name for call in service.calls] == ["a.json", "b.json"]

    with pytest.raises(ValueError, match="请选择"):
        collect_esmfold2_request_files("")


def test_server_task_filter_includes_partial_success_and_sorts_newest_first() -> None:
    jobs = [
        EsmFold2RemoteJob(
            job_id="old--20260814T010203Z--abcdef",
            job_name="old",
            model="fast",
            status="completed",
            progress_percent=100,
            record_count=1,
            total_residues=20,
            submitted_at="2026-08-14T01:02:03Z",
            updated_at="2026-08-14T01:03:03Z",
            remote_job_dir="/srv/jobs/old--20260814T010203Z--abcdef",
        ),
        EsmFold2RemoteJob(
            job_id="new--20260815T010203Z--abcdef",
            job_name="new_partial",
            model="full",
            status="completed_with_errors",
            progress_percent=100,
            record_count=1,
            total_residues=20,
            submitted_at="2026-08-15T01:02:03Z",
            updated_at="2026-08-15T01:03:03Z",
            remote_job_dir="/srv/jobs/new--20260815T010203Z--abcdef",
        ),
    ]

    visible, total, pages = filter_esmfold2_jobs(
        jobs,
        query="",
        status="completed",
        page=1,
        page_size=10,
    )

    assert [job.job_name for job in visible] == ["new_partial", "old"]
    assert (total, pages) == (2, 1)


def test_server_task_filter_searches_names_and_paginates_newest_first() -> None:
    jobs = [
        EsmFold2RemoteJob(
            job_id=f"screen_{index:02d}--202608{index:02d}T010203Z--abcdef",
            job_name=f"screen_{index:02d}",
            model="fast",
            status="running" if index % 2 else "completed",
            progress_percent=50 if index % 2 else 100,
            record_count=1,
            total_residues=20,
            submitted_at=f"2026-08-{index:02d}T01:02:03Z",
            updated_at=f"2026-08-{index:02d}T01:03:03Z",
            remote_job_dir=f"/srv/jobs/screen_{index:02d}",
        )
        for index in range(1, 13)
    ]

    visible, total, pages = filter_esmfold2_jobs(
        jobs,
        query="screen_",
        status="active",
        page=2,
        page_size=3,
    )

    assert [job.job_name for job in visible] == ["screen_05", "screen_03", "screen_01"]
    assert (total, pages) == (6, 2)


def test_server_task_filter_exposes_stopped_jobs() -> None:
    stopped = EsmFold2RemoteJob(
        job_id="stopped--20260815T010203Z--abcdef",
        job_name="stopped",
        model="full",
        status="cancelled",
        progress_percent=40,
        record_count=1,
        total_residues=20,
        submitted_at="2026-08-15T01:02:03Z",
        updated_at="2026-08-15T01:03:03Z",
        remote_job_dir="/srv/jobs/stopped--20260815T010203Z--abcdef",
    )

    visible, total, pages = filter_esmfold2_jobs(
        [stopped],
        query="",
        status="cancelled",
        page=1,
        page_size=10,
    )

    assert visible == [stopped]
    assert (total, pages) == (1, 1)


def test_defaults_are_full_quality_with_official_card_params() -> None:
    from il18_screen.esmfold2_panel import MODEL_LABELS

    assert next(iter(MODEL_LABELS)) == "Full"
    assert MODEL_LABELS["Full"] == "full"
    assert MODEL_LABELS["Fast"] == "fast"
    assert MODEL_LABELS.get("Fast（推荐：大批量 VHH 初筛）") is None


def test_apply_prediction_defaults_updates_controls_atomically() -> None:
    panel = cast(Any, object.__new__(EsmFold2Panel))
    panel.model_label = _Value("Full")
    panel.num_loops = _Value("3")
    panel.num_sampling_steps = _Value("50")
    panel.num_diffusion_samples = _Value("1")
    panel.seed = _Value("0")
    panel.num_seeds = _Value("5")
    panel.lm_dropout = _Value("0.3")

    panel.apply_prediction_defaults(
        "fast",
        EsmFold2Parameters(
            num_loops=4,
            num_sampling_steps=80,
            num_diffusion_samples=2,
            seed=11,
            lm_dropout=0.45,
        ),
        7,
    )

    assert panel.model_label.get() == "Fast"
    assert panel.num_loops.get() == "4"
    assert panel.num_sampling_steps.get() == "80"
    assert panel.num_diffusion_samples.get() == "2"
    assert panel.seed.get() == "11"
    assert panel.num_seeds.get() == "7"
    assert panel.lm_dropout.get() == "0.45"
    assert panel._parameters().lm_dropout == 0.45

    before = tuple(
        variable.get()
        for variable in (
            panel.model_label,
            panel.num_loops,
            panel.num_sampling_steps,
            panel.num_diffusion_samples,
            panel.seed,
            panel.num_seeds,
            panel.lm_dropout,
        )
    )
    with pytest.raises(ValueError, match="种子数"):
        panel.apply_prediction_defaults("full", EsmFold2Parameters(), 21)
    assert tuple(
        variable.get()
        for variable in (
            panel.model_label,
            panel.num_loops,
            panel.num_sampling_steps,
            panel.num_diffusion_samples,
            panel.seed,
            panel.num_seeds,
            panel.lm_dropout,
        )
    ) == before


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk layout contract")
def test_submission_parameters_do_not_share_grid_cells_on_narrow_windows(
    tmp_path: Path,
) -> None:
    root = tk.Tk()
    root.withdraw()
    try:
        panel = EsmFold2Panel(
            root,
            project_root=tmp_path,
            research_root=tmp_path,
            default_profile=EsmFold2ServerProfile(),
            default_parameters=EsmFold2Parameters(lm_dropout=0.42),
        )
        panel.pack(fill="both", expand=True)
        root.geometry("760x700")
        root.update_idletasks()

        visible_texts = {
            str(child.cget("text")).strip()
            for child in panel.winfo_children()
            if isinstance(child, (tk.Label, ttk.Label, ttk.LabelFrame))
            and str(child.cget("text")).strip()
        }
        all_texts = {
            str(widget.cget("text")).strip()
            for widget in _descendants(panel)
            if isinstance(
                widget,
                (tk.Label, tk.Button, ttk.Label, ttk.Button, ttk.LabelFrame, ttk.Radiobutton),
            )
            and str(widget.cget("text")).strip()
        }
        assert "服务器登录" in visible_texts
        assert "ESMFold2 服务器连接" not in all_texts
        assert "保存资料" in all_texts
        assert "任务实体" in all_texts
        assert "批量任务" in all_texts
        assert "提交已有 JSON" in all_texts
        assert "提交" in all_texts
        assert "搜索任务" in all_texts
        assert "已完成" in all_texts
        assert "运行中" in all_texts
        assert "打开下载目录" in all_texts
        assert not ({"停止", "删除", "重试"} & all_texts)
        assert panel.transfer_status.get() == ""

        parameters = panel.submit_button.master
        occupied: set[tuple[int, int]] = set()
        for child in parameters.winfo_children():
            info = cast(tk.Widget, child).grid_info()
            row = int(info["row"])
            column = int(info["column"])
            columnspan = int(info["columnspan"])
            cells = {(row, current) for current in range(column, column + columnspan)}
            assert occupied.isdisjoint(cells)
            occupied.update(cells)

        assert panel.model_label.get() == "Full"
        assert panel.lm_dropout.get() == "0.42"
        assert "Full（质量优先·当前无MSA输入）" not in panel.model_label.get()
        horizontal_scrollbars = [
            widget
            for widget in _descendants(panel)
            if isinstance(widget, ttk.Scrollbar) and str(widget.cget("orient")) == "horizontal"
        ]
        assert horizontal_scrollbars
        assert str(panel.tree.cget("xscrollcommand"))
    finally:
        root.destroy()


def _descendants(widget: tk.Misc) -> list[tk.Misc]:
    descendants: list[tk.Misc] = []
    for child in widget.winfo_children():
        descendants.append(child)
        descendants.extend(_descendants(child))
    return descendants
