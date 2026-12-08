# -*- coding: utf-8 -*-
"""QQ NT 数据库定位器

负责探测本地磁盘中的 QQ NT 数据目录及核心数据库文件（nt_msg.db、profile_info.db 等）。
探测只读，不写回配置文件；需要切换账号时使用 ``--set-account``。
"""

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .config import QQConfigManager

DEFAULT_ROOTS = (
    Path(r"Z:\Tencent Files"),
    Path.home() / "Documents" / "Tencent Files",
    Path(r"C:\Tencent Files"),
    Path(r"D:\Tencent Files"),
)


class QQNTLocator:
    """QQ NT 本地数据库探测器"""

    def __init__(self, config_manager: Optional[QQConfigManager] = None):
        self.config_mgr = config_manager or QQConfigManager()

    def get_candidate_roots(self) -> List[Path]:
        roots: List[Path] = []
        cfg_dir = self.config_mgr.get_db_dir()
        if cfg_dir:
            path = Path(cfg_dir)
            if path.exists():
                roots.append(path)
        for candidate in DEFAULT_ROOTS:
            if candidate.exists() and candidate not in roots:
                roots.append(candidate)
        return roots

    def _account(self, uin: int, db_dir: Path) -> Dict[str, Path]:
        return {
            "uin": uin,
            "db_dir": db_dir,
            "nt_msg": db_dir / "nt_msg.db",
            "profile_info": db_dir / "profile_info.db",
        }

    def find_all_accounts(self) -> List[Dict[str, Path]]:
        """发现所有存在有效 ``nt_qq/nt_db/nt_msg.db`` 的账号目录。"""
        accounts: List[Dict[str, Path]] = []
        for root in self.get_candidate_roots():
            if root.name == "nt_db" and (root / "nt_msg.db").exists():
                uin = 0
                for part in root.parts:
                    if part.isdigit():
                        uin = int(part)
                accounts.append(self._account(uin, root))
                continue
            if not root.is_dir():
                continue
            for sub in root.iterdir():
                if not (sub.is_dir() and sub.name.isdigit()):
                    continue
                nt_db = sub / "nt_qq" / "nt_db"
                if (nt_db / "nt_msg.db").exists():
                    accounts.append(self._account(int(sub.name), nt_db))
        return accounts

    def get_default_account(self) -> Tuple[int, Path, Path, Path]:
        """返回 (uin, db_dir, nt_msg_path, profile_info_path)，不写配置。"""
        accounts = self.find_all_accounts()
        if not accounts:
            raise FileNotFoundError(
                "未在常见路径中探测到 QQ NT 的 nt_db 目录。请在 config.json 的 "
                "qqnt.db_dir 中指定，或使用 qqnt-cli doctor --set-account <QQ号>。"
            )
        wanted = self.config_mgr.get_uin()
        target = None
        if wanted:
            target = next((acc for acc in accounts if acc["uin"] == wanted), None)
        if target is None:
            target = accounts[0]
        return target["uin"], target["db_dir"], target["nt_msg"], target["profile_info"]

    def set_account(self, uin: Optional[int] = None) -> Tuple[int, Path]:
        """显式切换账号并持久化，返回 (uin, db_dir)。"""
        accounts = self.find_all_accounts()
        if not accounts:
            raise FileNotFoundError("未探测到任何 QQ NT 账号目录")
        if uin is None:
            target = accounts[0]
        else:
            matches = [acc for acc in accounts if acc["uin"] == int(uin)]
            if not matches:
                raise FileNotFoundError(f"未找到 QQ 号 {uin} 的数据目录")
            target = matches[0]
        self.config_mgr.set_uin(target["uin"])
        self.config_mgr.set_db_dir(target["db_dir"])
        self.config_mgr.save()
        return target["uin"], target["db_dir"]
