"""只读 MS-CFB（OLE2 Compound File Binary）解析器（r355，MSG 格式扩展）。

不引入 olefile（供应链锁定，零新增依赖）；按 MS-CFB 规范纯手工解析：
  头部 512 字节（D0 CF 11 E0 A1 B1 1A E1 签名）→ DIFAT → FAT → 目录树
  → 常规流（>= 迷你截断）与迷你流（< 4096，经 Root 的迷你流容器）。

只读不写：MSG 重建走「属性流 → 标准 MIME」路径（见 msg_handler.py），
不回写 CFB（写侧复杂度不可控且无必要）。

仅用于脱敏器内部读 .msg（Outlook OLE 邮件），未对任意 OLE 文件做完备性
保证；解析失败抛 OSError，由上层按「不支持的文件类型」隔离，不中断批次。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Dict, List, Optional, Union

_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FREE = 0xFFFFFFFF
_ENDOFCHAIN = 0xFFFFFFFE
_FATSECT = 0xFFFFFFFD
_DIFSECT = 0xFFFFFFFC
# 目录对象类型
_ROOT, _STORAGE, _STREAM = 5, 1, 2

_HEADER_SIZE = 512


@dataclass
class DirEntry:
    """目录项：类型 + 名称 + 父链 + 流定位（start/size）。"""

    idx: int
    name: str
    typ: int
    left: int
    right: int
    child: int
    start: int
    size: int
    parent: int = -1
    # r355：路径以「/」分隔的稳定标识（Root 本身不计入）
    path: str = ""

    @property
    def is_stream(self) -> bool:
        return self.typ == _STREAM


class OleFile:
    """只读打开一个 CFB 文件；entry_by_path 与 read 是唯一对外消费面。"""

    @staticmethod
    def _read_source(path: str) -> bytes:
        """整读文件（with 守夜，读完即关闭，避免文件长期锁定/句柄泄露）。"""
        with open(path, "rb") as fh:
            return fh.read()

    def __init__(self, source: Union[str, bytes]) -> None:
        self._data: bytes = (
            source if isinstance(source, bytes)
            else self._read_source(source))
        if self._data[:8] != _SIGNATURE:
            raise OSError("不是有效的 OLE/CFB 文件（MSG 头部签名不符）")
        if len(self._data) < _HEADER_SIZE:
            raise OSError("OLE/CFB 文件过短（不足 512 字节头部）")
        (self._ssz,) = struct.unpack_from("<H", self._data, 0x1E)   # 常规扇区移位
        (self._msz,) = struct.unpack_from("<H", self._data, 0x20)   # 迷你扇区移位
        (self._nfat,) = struct.unpack_from("<I", self._data, 0x2C)
        (self._dir_start,) = struct.unpack_from("<I", self._data, 0x30)
        (self._mini_cutoff,) = struct.unpack_from("<I", self._data, 0x38)
        (self._minifat_start,) = struct.unpack_from("<I", self._data, 0x3C)
        (self._nminifat,) = struct.unpack_from("<I", self._data, 0x40)
        (self._difat_start,) = struct.unpack_from("<I", self._data, 0x44)
        (self._ndifat,) = struct.unpack_from("<I", self._data, 0x48)
        if self._ssz < 7 or self._msz < 6:
            raise OSError("OLE/CFB 扇区参数异常")
        self._sect = 1 << self._ssz          # 512
        self._msect = 1 << self._msz         # 64
        self._fat = self._read_fat()
        self._entries = self._read_dir()
        self._minifat = self._read_minifat()
        self._by_path: Dict[str, int] = {
            e.path: e.idx for e in self._entries if e.typ == _STREAM}

    # ---------- 基础读 ----------

    def _sector(self, n: int) -> bytes:
        """读第 n 个文件扇区（文件偏移 = (n + 1) * sector_size）。"""
        off = (n + 1) * self._sect
        if off + self._sect > len(self._data):
            raise OSError("OLE/CFB 扇区越界（文件被截断）")
        return self._data[off:off + self._sect]

    def _chain(self, fat: List[int], start: int, sect: int,
               data: Optional[bytes]) -> bytes:
        """沿 FAT/迷你 FAT 链拼出完整流；带环保护。"""
        out: List[bytes] = []
        seen = set()
        cur = start
        while cur != _ENDOFCHAIN and cur not in (_FREE, _FATSECT, _DIFSECT):
            if cur in seen or cur >= len(fat):
                raise OSError("OLE/CFB 流链异常（环或越界）")
            seen.add(cur)
            if data is None:
                out.append(self._sector(cur))
            else:  # 迷你流：容器数据按迷你扇区切
                off = cur * self._msect
                if off + self._msect > len(data):
                    raise OSError("OLE/CFB 迷你流越界")
                out.append(data[off:off + self._msect])
            cur = fat[cur]
        return b"".join(out)

    def _read_fat(self) -> List[int]:
        """DIFAT（头内 109 项 + 链式 DIFAT 扇区）→ 读全部 FAT 扇区拼成数组。"""
        difat = list(struct.unpack_from("<109I", self._data, 0x4C))
        cur, hops = self._difat_start, 0
        while cur != _ENDOFCHAIN and cur not in (_FREE, _FATSECT, _DIFSECT):
            if hops > 65536:
                raise OSError("OLE/CFB DIFAT 链异常")
            raw = self._sector(cur)
            per = self._sect // 4 - 1
            vals = struct.unpack_from(f"<{per}I", raw, 0)
            difat.extend(v for v in vals if v not in (_FREE, _ENDOFCHAIN))
            cur = struct.unpack_from("<I", raw, self._sect - 4)[0]
            hops += 1
        fat: List[int] = []
        for i, s in enumerate(difat[:self._nfat]):
            if s in (_FREE, _FATSECT, _DIFSECT):
                continue
            fat.extend(struct.unpack(
                f"<{self._sect // 4}I", self._sector(s)))
        return fat

    def _read_dir(self) -> List[DirEntry]:
        """目录扇区链 → 全部 128 字节目录项；随后补父链与路径。"""
        raw = self._chain(self._fat, self._dir_start, self._sect, None)
        entries: List[DirEntry] = []
        for i in range(len(raw) // 128):
            off = i * 128
            (nlen,) = struct.unpack_from("<H", raw, off + 64)
            typ = raw[off + 66]
            if typ not in (_ROOT, _STORAGE, _STREAM):
                continue  # 未分配项
            name = raw[off:off + max(0, min(nlen, 64)) - 2].decode(
                "utf-16-le", errors="replace") if nlen >= 2 else ""
            left, right, child = struct.unpack_from("<3I", raw, off + 68)
            start = struct.unpack_from("<I", raw, off + 116)[0]
            size = struct.unpack_from("<Q", raw, off + 120)[0]
            entries.append(DirEntry(
                i, name, typ, left, right, child, start, size))
        # DFS 生成路径：stack 携带「父路径」；pop 时算自身路径 =
        # 父路径 + "/" + 名字（父为 Root 或空则只有名字）。
        # Root 的子项路径 = 子项名字（Root 本身不计入路径）。
        root = entries[0] if entries else None
        if root is None or root.typ != _ROOT:
            raise OSError("OLE/CFB 缺少 Root Entry")
        seen = {0}
        stack = []
        if root.child != _FREE and root.child < len(entries):
            stack.append((entries[root.child], ""))
        while stack:
            e, parent = stack.pop()
            if e.idx in seen:
                continue
            seen.add(e.idx)
            e.path = (parent + "/" + e.name) if parent else e.name
            child_base = e.path if e.typ != _ROOT else ""
            for c in (e.left, e.right):
                if c != _FREE and c < len(entries) and c not in seen:
                    stack.append((entries[c], parent))
            if e.child != _FREE and e.child < len(entries) \
                    and e.child not in seen:
                stack.append((entries[e.child], child_base))
        return entries

    def _read_minifat(self) -> List[int]:
        """迷你 FAT 扇区链 → 数组。"""
        fat: List[int] = []
        cur, hops = self._minifat_start, 0
        while cur != _ENDOFCHAIN and cur not in (_FREE, _FATSECT, _DIFSECT):
            if hops > 65536:
                raise OSError("OLE/CFB 迷你 FAT 链异常")
            fat.extend(struct.unpack(
                f"<{self._sect // 4}I", self._sector(cur)))
            cur = self._fat[cur]
            hops += 1
        return fat[:self._nminifat * (self._sect // 4)]

    # ---------- 对外 ----------

    def iter_paths(self) -> List[str]:
        """全部流路径（「/」分隔；storages 用名字做中间段）。"""
        return sorted(self._by_path)

    def iter_storage_paths(self) -> List[str]:
        """全部 storage 路径（r355：MSG 附件/收件人按 storage 枚举——
        storage 不是流，不在 iter_paths 里）。"""
        return sorted({e.path for e in self._entries
                       if e.typ == _STORAGE and e.path})

    def read(self, path: str) -> bytes:
        """按路径读流内容；路径不存在/不是流抛 KeyError。"""
        idx = self._by_path.get(path)
        if idx is None:
            raise KeyError(path)
        e = self._entries[idx]
        if e.size >= self._mini_cutoff and e.typ == _STREAM:
            return self._chain(self._fat, e.start, self._sect, None)[:e.size]
        # 迷你流：容器 = Root Entry 的流
        root = self._entries[0]
        container = self._chain(self._fat, root.start, self._sect, None)
        raw = self._chain(self._minifat, e.start, self._msect, container)
        return raw[:e.size]

    def children(self, path: str) -> List[str]:
        """某 storage 的直接子项路径（供 MSG 按 attach/recip storage 遍历）。"""
        want = path.rstrip("/")
        out: List[str] = []
        for e in self._entries:
            if e.typ == _STORAGE and e.path == want:
                for c in (e.left, e.right, e.child):
                    if c < len(self._entries) and c != _FREE:
                        cc = self._entries[c]
                        if cc.path and cc.path != want and (
                                cc.path.rsplit("/", 1)[0] == want
                                or (want == "" and "/" not in cc.path)):
                            out.append(cc.path)
        return sorted(set(out))
