"""One local queue owner; Windows releases the lock if its process dies."""
import msvcrt
import os
from pathlib import Path

class FileLease:
    def __init__(self,path):self.path=Path(path);self.file=None
    def __enter__(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        for part in (self.path,*self.path.parents):
            if part.is_symlink() or getattr(part,'is_junction',lambda:False)():raise PermissionError('QUEUE_LINK_REJECTED')
        if self.path.exists() and self.path.stat().st_nlink!=1:raise PermissionError('QUEUE_HARDLINK_REJECTED')
        self.file=self.path.open('a+b')
        if self.path.stat().st_size==0:self.file.write(b'0');self.file.flush()
        self.file.seek(0)
        try:msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            self.file.close();self.file=None;raise BlockingIOError('ANOTHER_QUEUE_OWNER_IS_ACTIVE')
        return self
    def __exit__(self,*args):
        if self.file:
            self.file.seek(0);msvcrt.locking(self.file.fileno(),msvcrt.LK_UNLCK,1);self.file.close();self.file=None
