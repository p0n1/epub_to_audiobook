"""Windows handle operations for local server storage and spawned workers."""

import _winapi
import ctypes as ct
import msvcrt
import os
import stat
from contextlib import ExitStack, contextmanager
from ctypes.wintypes import DWORD, HANDLE
from pathlib import Path

import pywintypes
import win32api
import win32con
import win32job
import win32security

kernel = ct.WinDLL("kernel32", use_last_error=True)

FILE_LIST_DIRECTORY = 1
FILE_READ_ATTRIBUTES = 0x80
OPEN_REPARSE_POINT = 0x00200000
BACKUP_SEMANTICS = 0x02000000
SHARE_READ = 1
SHARE_READ_WRITE = 3
SHARE_DELETE = 4
READ_CONTROL = 0x20000


def _check(ok):
    if not ok:
        raise ct.WinError(ct.get_last_error())


def is_reparse_point(path):
    # Unlike lstat, this also catches non-name-surrogate reparse points.
    kernel.GetFileAttributesW.restype = DWORD
    attributes = kernel.GetFileAttributesW(ct.c_wchar_p(str(path)))
    if attributes == 0xFFFFFFFF:
        if ct.get_last_error() in (2, 3):  # file/path not found
            return False
        raise ct.WinError(ct.get_last_error())
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _attributes(handle):
    # FileAttributeTagInfo reports even reparse tags that lstat follows.
    info = (DWORD * 2)()
    _check(
        kernel.GetFileInformationByHandleEx(HANDLE(handle), 9, info, ct.sizeof(info))
    )
    if info[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PermissionError("Unsafe reparse point")
    return info[0]


@contextmanager
def pin_directory(path, *, private=False):
    """Deny rename/delete of each component while opening the next one."""
    path = Path(os.path.abspath(path))
    with ExitStack() as stack:
        for part in (*reversed(path.parents), path):
            handle = _winapi.CreateFile(
                str(part),
                FILE_READ_ATTRIBUTES
                # Attribute-only handles do not participate in share checks.
                # The volume root itself cannot be renamed.
                | (FILE_LIST_DIRECTORY if part != part.parent else 0)
                | (READ_CONTROL if private and part == path else 0),
                # Replacing credentials opens the target directory for write.
                # Keep the directory itself pinned by denying delete sharing.
                SHARE_READ_WRITE if private and part == path else SHARE_READ,
                0,
                3,
                BACKUP_SEMANTICS | OPEN_REPARSE_POINT,
                0,
            )
            stack.callback(_winapi.CloseHandle, handle)
            if not _attributes(handle) & stat.FILE_ATTRIBUTE_DIRECTORY:
                raise NotADirectoryError
        if private:
            require_private(handle)
        yield


def open_file(path, *, lock=False):
    """Open the actual object, never a reparse target. Transfer ownership to CRT."""
    with pin_directory(path.parent):
        handle = _winapi.CreateFile(
            str(path),
            0xC0000000 if lock else 0x80000000,
            SHARE_READ_WRITE if lock else SHARE_READ | SHARE_DELETE,
            0,
            4 if lock else 3,
            OPEN_REPARSE_POINT,
            0,
        )
        try:
            _attributes(handle)
            return msvcrt.open_osfhandle(
                handle, os.O_BINARY | (os.O_RDWR if lock else os.O_RDONLY)
            )
        except BaseException:
            _winapi.CloseHandle(handle)
            raise


def require_private(handle):
    """Verify the owner and DACL on the open object, including inherited grants."""
    try:
        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
        )
        user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        descriptor = win32security.GetSecurityInfo(
            handle,
            win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION
            | win32security.DACL_SECURITY_INFORMATION,
        )
        trusted = (
            user,
            win32security.ConvertStringSidToSid("S-1-5-18"),  # LocalSystem
            win32security.ConvertStringSidToSid("S-1-5-32-544"),  # Administrators
        )
        acl = descriptor.GetSecurityDescriptorDacl()
        if descriptor.GetSecurityDescriptorOwner() not in trusted or acl is None:
            raise PermissionError("Private server storage required")
        # Python's mkdir(0o700) grants OWNER RIGHTS to the verified owner.
        allowed = (*trusted, win32security.ConvertStringSidToSid("S-1-3-4"))
        for i in range(acl.GetAceCount()):
            ace = acl.GetAce(i)
            kind = ace[0][0]
            if kind == win32security.ACCESS_DENIED_ACE_TYPE:
                continue
            if kind != win32security.ACCESS_ALLOWED_ACE_TYPE or ace[2] not in allowed:
                raise PermissionError("Private server storage required")
    except pywintypes.error as exc:
        raise PermissionError("Cannot verify private server storage") from exc


def isolate_worker():
    """The worker owns the sole, non-inheritable job handle until process exit."""
    try:
        # pywin32 requires a string name. Win32 needs NULL for an unnamed job.
        kernel.CreateJobObjectW.restype = HANDLE
        handle = kernel.CreateJobObjectW(None, None)
        _check(handle)
        job = pywintypes.HANDLE(handle)
        info = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, info)
        limits["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        win32job.SetInformationJobObject(job, info, limits)
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        # Leave closing to Windows on exit, even during interpreter shutdown.
        job.Detach()
    except pywintypes.error as exc:
        raise ct.WinError(exc.winerror) from exc
