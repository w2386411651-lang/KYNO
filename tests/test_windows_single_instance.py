from __future__ import annotations

import pytest

from il18_screen.windows_single_instance import acquire_single_instance


class _FakeKernel32:
    def __init__(self, *, handle: int | None, last_error: int) -> None:
        self.handle = handle
        self.last_error = last_error
        self.closed: list[int] = []

    def CreateMutexW(
        self,
        _security_attributes: object | None,
        _initial_owner: bool,
        _name: str,
    ) -> int | None:
        return self.handle

    def GetLastError(self) -> int:
        return self.last_error

    def CloseHandle(self, handle: int) -> int:
        self.closed.append(handle)
        return 1


def test_first_windows_instance_owns_mutex_until_closed() -> None:
    kernel32 = _FakeKernel32(handle=101, last_error=0)

    instance = acquire_single_instance(windows=True, kernel32=kernel32)

    assert instance.already_running is False
    assert kernel32.closed == []
    instance.close()
    assert kernel32.closed == [101]
    instance.close()
    assert kernel32.closed == [101]


def test_second_windows_instance_is_rejected_and_releases_duplicate_handle() -> None:
    kernel32 = _FakeKernel32(handle=202, last_error=183)

    instance = acquire_single_instance(windows=True, kernel32=kernel32)

    assert instance.already_running is True
    assert kernel32.closed == [202]


def test_non_windows_runtime_is_a_noop() -> None:
    instance = acquire_single_instance(windows=False)

    assert instance.already_running is False
    instance.close()


@pytest.mark.parametrize("handle", [0, None])
def test_mutex_creation_failure_is_not_silently_ignored(handle: int | None) -> None:
    kernel32 = _FakeKernel32(handle=handle, last_error=5)

    with pytest.raises(OSError, match="Windows mutex") as raised:
        acquire_single_instance(windows=True, kernel32=kernel32)

    assert raised.value.errno == 5
    assert kernel32.closed == []
