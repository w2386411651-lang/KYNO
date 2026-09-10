from il18_screen import __version__
from il18_screen.gui import APP_TITLE, KYNO_FULL_NAME


def test_patch_version_is_visible_inside_application_only() -> None:
    assert __version__ == "0.5.16"
    assert APP_TITLE == "KYNO"
    assert KYNO_FULL_NAME == "Kyinno Intelligent Research Assistant"
