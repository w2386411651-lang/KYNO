from pathlib import Path

from PIL import Image

import il18_screen.gui as gui_module
from il18_screen.gui import (
    APP_MIN_HEIGHT,
    APP_MIN_WIDTH,
    DEFAULT_WORKSPACE_TAB,
    KYINNO_WEBSITE,
    NAVIGATION_LABELS,
    RELEASE_HIDDEN_WORKSPACE_KEYS,
    SCROLLABLE_WORKSPACE_KEYS,
    SIDEBAR_MIN_WIDTH,
    WORKSPACE_MIN_WIDTH,
    _rounded_rectangle_points,
    load_af3_json_target_defaults,
    ui_asset_path,
)
from il18_screen.ui_layout import bounded_window_geometry


def test_official_white_logo_is_packaged_for_the_sidebar() -> None:
    logo = ui_asset_path("KYINNO_logo_white.png")

    assert logo.is_file()
    assert logo.stat().st_size > 0


def test_colored_company_logo_is_packaged_for_the_about_workspace() -> None:
    logo = ui_asset_path("KYINNO_logo_color.png")

    assert logo.is_file()
    assert logo.stat().st_size > 0


def test_kyno_application_icon_is_packaged_at_windows_icon_sizes() -> None:
    icon = Image.open(ui_asset_path("KYNO_k_icon.ico"))

    assert (256, 256) in icon.ico.sizes()
    assert (32, 32) in icon.ico.sizes()


def test_sidebar_logo_has_transparent_right_safety_margin() -> None:
    image = Image.open(ui_asset_path("KYINNO_logo_white.png"))
    alpha_bounds = image.getchannel("A").getbbox()

    assert alpha_bounds is not None
    assert alpha_bounds[2] <= image.width - 8


def test_navigation_rounded_rectangle_repeats_corner_control_points() -> None:
    points = _rounded_rectangle_points(200, 48, 11)

    assert points[:8] == (12, 1, 12, 1, 188, 1, 188, 1)
    assert points[-8:] == (1, 36, 1, 12, 1, 12, 1, 1)
    assert len(points) == 40


def test_kyinno_website_link_uses_the_official_https_url() -> None:
    assert KYINNO_WEBSITE == "https://www.kyinno.com/"


def test_release_sidebar_only_exposes_current_product_workspaces() -> None:
    assert tuple(NAVIGATION_LABELS.values()) == (
        "AlphaFold 3",
        "ESMFold2",
        "Boltz-2",
        "文件提取",
        "文本转换",
        "序列分析",
        "设置",
    )
    assert DEFAULT_WORKSPACE_TAB == "alphafold"
    assert RELEASE_HIDDEN_WORKSPACE_KEYS == frozenset({"vhh_admission"})
    assert "vhh_admission" not in NAVIGATION_LABELS
    assert not hasattr(gui_module.BatchApp, "_open_navigator")
    assert hasattr(gui_module.BatchApp, "_build_vhh_admission_tab")


def test_resizable_sidebar_has_safe_minimum_widths() -> None:
    assert SIDEBAR_MIN_WIDTH >= 180
    assert WORKSPACE_MIN_WIDTH >= 680
    assert APP_MIN_WIDTH <= 900
    assert APP_MIN_HEIGHT <= 620


def test_all_tall_workspaces_support_small_window_scrolling() -> None:
    assert SCROLLABLE_WORKSPACE_KEYS == frozenset(
        {
            "vhh_admission",
            "alphafold",
            "esmfold2",
            "boltz_local",
            "boltz_server",
            "af3_extract",
            "text_table",
            "sequence_properties",
            "settings",
            "about",
        }
    )


def test_about_copy_keeps_identity_without_runtime_or_data_policy() -> None:
    source_path = Path(gui_module.__file__)
    source = source_path.read_text(encoding="utf-8")

    assert "运行方式：本地 Windows 桌面程序" not in source
    assert "数据原则：默认不上传实验室序列或结构" not in source


def test_about_information_reflows_to_one_column_on_narrow_workspaces() -> None:
    layout = getattr(gui_module, "_about_information_column_count", None)

    assert callable(layout)
    assert layout(640) == 1
    assert layout(900) == 2


def test_dialog_geometry_is_bounded_by_the_available_work_area() -> None:
    assert bounded_window_geometry(
        1060,
        820,
        screen_width=1024,
        screen_height=768,
    ) == (984, 728)
    assert bounded_window_geometry(
        760,
        700,
        screen_width=1366,
        screen_height=768,
    ) == (760, 700)


def test_af3_json_target_defaults_are_loaded_from_configuration(tmp_path) -> None:
    config = tmp_path / "target.yaml"
    config.write_text(
        "target:\n  name: IL13\n  sequence: ACDEFGHIKLMNPQRSTVWYACDEFGHIKLMNPQRSTVWY\n",
        encoding="utf-8",
    )

    assert load_af3_json_target_defaults(config) == (
        "IL13",
        "ACDEFGHIKLMNPQRSTVWYACDEFGHIKLMNPQRSTVWY",
    )
