"""Exclusive Linux directory publication, including older libc distributions."""
import ctypes
import errno
import os
from pathlib import Path
import platform
import stat
import sys


def _rename(source, destination):
    if not sys.platform.startswith('linux'):
        raise OSError(errno.ENOTSUP,'Exclusive directory publication requires Linux')
    libc=ctypes.CDLL(None,use_errno=True)
    old,new=os.fsencode(source),os.fsencode(destination)
    function=getattr(libc,'renameat2',None)
    if function is not None:
        function.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
        function.restype=ctypes.c_int
        result=function(-100,old,-100,new,1)
    else:
        # Linux UAPI: x86_64 syscall_64.tbl and asm-generic/unistd.h.
        number={'x86_64':316,'aarch64':276}.get(platform.machine())
        if number is None or ctypes.sizeof(ctypes.c_void_p)!=8:
            raise OSError(errno.ENOTSUP,'Unsupported architecture for exclusive publication')
        function=libc.syscall
        function.restype=ctypes.c_long
        result=function(ctypes.c_long(number),ctypes.c_int(-100),ctypes.c_char_p(old),
                        ctypes.c_int(-100),ctypes.c_char_p(new),ctypes.c_uint(1))
    if result:
        error=ctypes.get_errno()
        raise OSError(error,os.strerror(error),os.fspath(destination))


def publish(source,destination):
    source,destination=Path(source).absolute(),Path(destination).absolute()
    if any(b'\0' in os.fsencode(path) for path in (source,destination)):
        raise ValueError('Publication path contains NUL')
    if source.resolve()!=source or destination.parent.resolve()!=destination.parent:
        raise OSError(errno.EINVAL,'Publication paths must not contain symlinks')
    if not stat.S_ISDIR(source.lstat().st_mode) or not destination.parent.is_dir():
        raise OSError(errno.ENOTDIR,'Publication source and parent must be directories')
    if source==destination or source in destination.parents:
        raise OSError(errno.EINVAL,'Publication destination must be outside staging')
    _rename(source,destination)
    for directory in {source.parent,destination.parent}:
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try: os.fsync(fd)
        finally: os.close(fd)
