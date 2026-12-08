# -*- coding: utf-8 -*-
"""只读在线数据库访问层 (Live Database Access)

本包提供不落副本的 SQLCipher 数据库读取能力：

- ``layout``   描述不同客户端的物理页布局
- ``cipher``   负责密钥派生、整页解密与页级完整性校验
- ``wal``      解析并校验 WAL 中当前世代的已提交帧
- ``vfs``      以 SQLite 自定义 VFS 的形式按需解密命中的页
- ``database`` 组装上述组件，给出只读连接

设计约束：

1. 绝不写入源数据库及其 ``-wal``/``-shm``。
2. 只读连接使用 ``immutable=1``，由本包在用户态回放 WAL，避免与正在运行的
   客户端争抢 SQLite 共享内存锁。
3. 每一页都做 HMAC 校验，并发写入造成的撕裂读会被识别并重试。
"""

from .cipher import PageCipher
from .database import DEFAULT_CACHE_BYTES, DecryptedDatabase
from .errors import (
    CipherError,
    DatabaseError,
    LockBytePageExclusion,
    PageAuthError,
    WrongKeyError,
)
from .layout import QQNT_LAYOUT, WECHAT_LAYOUT, PageLayout
from .wal import WalSnapshot

__all__ = [
    "DEFAULT_CACHE_BYTES",
    "CipherError",
    "DatabaseError",
    "DecryptedDatabase",
    "LockBytePageExclusion",
    "PageAuthError",
    "PageCipher",
    "PageLayout",
    "QQNT_LAYOUT",
    "WECHAT_LAYOUT",
    "WalSnapshot",
    "WrongKeyError",
]
