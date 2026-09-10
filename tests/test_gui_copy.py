import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_primary_gui_copy_is_concise() -> None:
    source = (PROJECT_ROOT / "src" / "il18_screen" / "gui.py").read_text(
        encoding="utf-8"
    )

    removed_copy = (
        "手动单条双蛋白预测",
        "使用手动输入开始预测",
        "仅生成 YAML",
        "仅生成批量 YAML",
        "仅生成工作流 JSON",
        "仅生成批量 JSON",
        "2. 仅导出所选文件",
        "程序只生成标准 Boltz YAML 后运行",
        "完整预测（推荐）",
        "标准节省（推荐）",
    )
    assert not any(copy in source for copy in removed_copy)

    expected_copy = (
        "单条任务",
        "生成 YAML",
        "生成并预测",
        "生成并提交",
        "导出所选",
        "推理模式",
    )
    assert all(copy in source for copy in expected_copy)


def test_server_login_copy_is_concise() -> None:
    for module_name in ("af3_remote.py", "boltz_remote.py"):
        source = (
            PROJECT_ROOT / "src" / "il18_screen" / module_name
        ).read_text(encoding="utf-8")
        assert "请输入密码。" in source
        assert "不会把" not in source


def test_gui_state_logic_does_not_parse_status_sentences() -> None:
    source = (PROJECT_ROOT / "src" / "il18_screen" / "gui.py").read_text(
        encoding="utf-8"
    )

    assert 'if "CUDA 加速内核：不可用" in message' not in source
    assert "AF3_RUN_MODE_LABELS[self.af3_run_mode.get()]" in source
    assert "TEXT_DELIMITER_LABELS[self.text_tool_delimiter.get()]" in source


def test_release_gui_excludes_specialized_benchmark_and_steap1_tools() -> None:
    source_path = PROJECT_ROOT / "src" / "il18_screen" / "gui.py"
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert not any(
        module.endswith(
            (
                "af3_msa_benchmark_assets",
                "af3_msa_benchmark_factory",
                "af3_msa_benchmark_remote",
                "af3_msa_benchmark_session",
                "steap1_workflow",
                "boltz_steap1_batch",
            )
        )
        for module in imported_modules
    )
    for removed_entry in (
        "MSA 动态领取池上线验证",
        "STEAP1 已知复合物验证",
        "STEAP1 多链模板",
        "_build_af3_msa_benchmark_panel",
        "_build_steap1_workflow_panel",
        "_build_boltz_steap1_template_controls",
    ):
        assert removed_entry not in source


def test_primary_tabs_use_concise_labels_without_tutorial_copy() -> None:
    source = (PROJECT_ROOT / "src" / "il18_screen" / "gui.py").read_text(
        encoding="utf-8"
    )

    removed_copy = (
        "任务名可自由填写",
        "新任务输入目录（自动）",
        "新任务结果目录（自动）",
        "所选任务下载目录（自动）",
        "多个种子用英文逗号分隔",
        "选择已有 JSON 文件或文件夹",
        "等待任务输入。",
        "支持 .yaml 和 .yml",
        "留空时会自动查找",
        "程序只生成标准 Boltz YAML",
        "列：name、target_sequence、vh_sequence、vl_sequence",
        "固定底座模式严格识别",
        "按同一模式瘦身服务器",
        "自动刷新：登录后启用",
        "将本次新搜索的 MSA 加入长期记忆",
        "输入单字母氨基酸序列；VHH、抗体链和普通蛋白都属于 Protein。",
        "样本并行上限控制单任务内的并行样本数。",
        "GPU 优先；CPU 用于无 CUDA 环境。",
        "粘贴原始全长序列（支持 FASTA）；自动映射截断结构编号。",
    )
    assert not any(copy in source for copy in removed_copy)
    assert "服务器项目" not in source
    assert 'text="服务器任务"' in source
    for concise_copy in (
        "任务目录",
        "结果目录",
        "下载目录",
        "任务名称",
        "文件后缀",
        "原始文本",
        "表格预览",
        "记住新 MSA",
    ):
        assert concise_copy in source


def test_server_history_refresh_is_manual_and_not_coupled_to_login() -> None:
    gui_source = (PROJECT_ROOT / "src" / "il18_screen" / "gui.py").read_text(
        encoding="utf-8"
    )
    esm_source = (
        PROJECT_ROOT / "src" / "il18_screen" / "esmfold2_panel.py"
    ).read_text(encoding="utf-8")

    af3_connected = gui_source[
        gui_source.index('elif kind == "af3_server_connected":') : gui_source.index(
            'elif kind == "af3_server_synced":'
        )
    ]
    boltz_connected = gui_source[
        gui_source.index('elif kind == "boltz_server_connected":') : gui_source.index(
            'elif kind == "boltz_server_synced":'
        )
    ]
    esm_connected = esm_source[
        esm_source.index('if kind == "connected":') : esm_source.index(
            'elif kind == "environment":'
        )
    ]

    assert "_sync_af3_server_projects" not in af3_connected
    assert "_sync_boltz_server_projects" not in boltz_connected
    assert "_check_environment" not in esm_connected
    for removed in (
        "af3_server_auto_refresh",
        "boltz_server_auto_refresh",
        "_af3_server_next_auto_sync",
        "_boltz_server_next_auto_sync",
        "_tick_af3_server_auto_refresh",
        "_tick_boltz_server_auto_refresh",
        "自动刷新：10 秒后",
    ):
        assert removed not in gui_source
    for removed in (
        "auto_refresh",
        "_next_auto_sync",
        "_maybe_auto_sync",
        "自动刷新：登录后启用",
        "自动刷新：同步中",
    ):
        assert removed not in esm_source

def test_other_primary_panels_use_concise_copy() -> None:
    panel_sources = {
        name: (PROJECT_ROOT / "src" / "il18_screen" / name).read_text(
            encoding="utf-8"
        )
        for name in (
            "sequence_properties_ui.py",
            "esmfold2_panel.py",
            "vhh_precomplex_panel.py",
            "esm_vhh_design_panel.py",
        )
    }

    sequence_source = panel_sources["sequence_properties_ui.py"]
    assert "需要计算净电荷的 pH" not in sequence_source
    assert "输入单字母氨基酸序列" not in sequence_source
    assert "等电点首选官方 IPC2.protein.svr19" not in sequence_source
    assert "电荷 pH 值" in sequence_source

    combined = "\n".join(panel_sources.values())
    for removed_copy in (
        "试跑建议",
        "热点示例",
        "路线说明",
        "数值是数量，不是科学评分",
    ):
        assert removed_copy not in combined


def test_af3_prediction_settings_use_two_column_layout() -> None:
    source = (PROJECT_ROOT / "src" / "il18_screen" / "gui.py").read_text(
        encoding="utf-8"
    )
    start = source.index('text="预测参数"')
    end = source.index('text="提交单条任务"', start)
    settings_source = source[start:end]

    assert "settings.columnconfigure(1, weight=1)" in settings_source
    assert "column=2" not in settings_source


def test_three_model_workspaces_share_entity_batch_and_portable_settings_entrypoints() -> None:
    gui_source = (PROJECT_ROOT / "src" / "il18_screen" / "gui.py").read_text(
        encoding="utf-8"
    )
    esm_source = (
        PROJECT_ROOT / "src" / "il18_screen" / "esmfold2_panel.py"
    ).read_text(encoding="utf-8")

    assert gui_source.count("PredictionEntityList(") >= 2
    assert "PredictionEntityList(" in esm_source
    assert gui_source.count("write_prediction_batch_template(") >= 2
    assert "write_prediction_batch_template(" in esm_source
    assert gui_source.count('text="下载横向模板…"') >= 2
    assert 'text="下载横向模板…"' in esm_source
    assert 'text="导出偏好"' in gui_source
    assert 'text="导入偏好"' in gui_source
    for label in ("起始种子", "种子数", "扩散样本", "循环次数"):
        assert label in gui_source
        assert label in esm_source
    af3_start = gui_source.index("def _build_alphafold_tab")
    af3_end = gui_source.index("def _add_af3_entity_editor", af3_start)
    af3_source = gui_source[af3_start:af3_end]
    assert 'text="起始种子"' in af3_source
    assert 'text="扩散样本"' in af3_source
    assert 'text="随机种子"' not in af3_source
    assert 'text="扩散采样"' not in af3_source
    for label in ("同步", "已停止"):
        assert label in esm_source
    assert "自动刷新" not in esm_source
    assert 'values=("10", "20", "50")' in esm_source
    assert 'msa_mode="auto" if self.boltz_use_msa_server.get() else "empty"' in gui_source
    assert "在线 MSA 会把蛋白序列发送到 MSA 服务" in gui_source


def test_server_and_file_tool_controls_wrap_for_narrow_windows() -> None:
    source = (PROJECT_ROOT / "src" / "il18_screen" / "gui.py").read_text(
        encoding="utf-8"
    )

    boltz_start = source.index("def _build_boltz_server_workspace")
    boltz_connection_start = source.index('tab, text="服务器登录"', boltz_start)
    boltz_connection_end = source.index('tab, text="服务器任务"', boltz_connection_start)
    boltz_connection = source[boltz_connection_start:boltz_connection_end]
    assert "connection.columnconfigure(3" not in boltz_connection
    assert "column=3" not in boltz_connection

    af3_start = source.index("def _build_alphafold_tab")
    af3_end = source.index("def _add_af3_entity_editor", af3_start)
    af3_source = source[af3_start:af3_end]
    assert "project_refresh = ttk.Frame(projects)" in af3_source
    assert "project_scoring = ttk.Frame(projects)" in af3_source

    file_tool_start = source.index("def _build_af3_extract_tab")
    file_tool_end = source.index("def _choose_af3_tool_source", file_tool_start)
    file_tool_source = source[file_tool_start:file_tool_end]
    assert "filters.columnconfigure(1, weight=1)" in file_tool_source
    assert 'text="双击切换选择"' not in file_tool_source
