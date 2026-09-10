from il18_screen import __version__
from il18_screen.release_notes import RELEASE_NOTES


def test_release_notes_keep_the_complete_history_and_current_kyno_release() -> None:
    # The About page consumes every release item as exactly (version, note).
    # Guard against a multi-paragraph entry accidentally becoming a 3+ tuple
    # and preventing the whole desktop application from starting.
    for version, note in RELEASE_NOTES:
        assert isinstance(version, str)
        assert isinstance(note, str)

    assert RELEASE_NOTES[0][0] == __version__
    assert "KYNO" in RELEASE_NOTES[0][1]
    assert "自动刷新" in RELEASE_NOTES[0][1]
    assert "同步" in RELEASE_NOTES[0][1]
    assert any(
        version == "0.5.14" and "科研分析" in note and "VHH准入" in note
        for version, note in RELEASE_NOTES
    )
    assert any(
        version == "0.4.1" and "75 aa 固定底座＋VHH" in note
        for version, note in RELEASE_NOTES
    )
    assert any(
        version == "0.4.0" and "VHH 家族 MSA 复用" in note
        for version, note in RELEASE_NOTES
    )
    assert RELEASE_NOTES[-1][0] == "0.0.1"
    assert "基础功能" in RELEASE_NOTES[-1][1]
    versions = [version for version, _note in RELEASE_NOTES]
    assert len(versions) == len(set(versions))
