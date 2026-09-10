"""Windows single-instance guard for the KYNO desktop application."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass
from typing import Protocol, cast

_ERROR_ALREADY_EXISTS = 183
_KYNO_MUTEX_NAME = r"Local\KYNO.F5DF6A23-2608-4797-B2C2-5EE390B37445"


class _Kernel32MutexApi(Protocol):
    def CreateMutexW(
        self,
        security_attributes: object | None,
        initial_owner: bool,
        name: str,
    ) -> int | None: ...

    def GetLastError(self) -> int: ...

    def CloseHandle(self, handle: int) -> int: ...


@dataclass(slots=True)
class SingleInstance:
    """One held Windows mutex, or a no-op handle on other platforms."""

    already_running: bool
    _handle: int | None = None
    _kernel32: _Kernel32MutexApi | None = None

    def close(self) -> None:
        handle = self._handle
        kernel32 = self._kernel32
        if handle is None or kernel32 is None:
            return
        self._handle = None
        kernel32.CloseHandle(handle)


def acquire_single_instance(
    *,
    windows: bool | None = None,
    kernel32: _Kernel32MutexApi | None = None,
) -> SingleInstance:
    """Acquire the process-wide KYNO mutex and identify duplicate launches."""

    is_windows = os.name == "nt" if windows is None else windows
    if not is_windows:
        return SingleInstance(already_running=False)
    if kernel32 is None:
        native_kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        native_kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        native_kernel32.CreateMutexW.restype = wintypes.HANDLE
        native_kernel32.GetLastError.argtypes = []
        native_kernel32.GetLastError.restype = wintypes.DWORD
        native_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        native_kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32 = cast(_Kernel32MutexApi, native_kernel32)
    handle = kernel32.CreateMutexW(None, False, _KYNO_MUTEX_NAME)
    if not handle:
        error_code = int(kernel32.GetLastError())
        raise OSError(error_code, "Windows mutex could not be created")
    if int(kernel32.GetLastError()) == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return SingleInstance(already_running=True)
    return SingleInstance(
        already_running=False,
        _handle=handle,
        _kernel32=kernel32,
    )
