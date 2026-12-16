#!/usr/bin/env python3
"""一键重打 downloads/VibeRemote-macOS.zip 与 downloads/VibeRemote-Windows.zip（保持可执行权限）。"""
import os
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DL_DIR = BASE_DIR / "downloads"
DL_DIR.mkdir(parents=True, exist_ok=True)


def pack_zip(out_zip: Path, root_name: str, files: list):
    tmp = out_zip.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel_name, exec_bit in files:
            src = BASE_DIR / rel_name
            if not src.exists():
                raise FileNotFoundError(f"缺少文件: {src}")
            zi = zipfile.ZipInfo(f"{root_name}/{rel_name}")
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o755 if exec_bit else 0o644) << 16
            zf.writestr(zi, src.read_bytes())
    os.replace(tmp, out_zip)
    print(f"[OK] {out_zip.name} ({out_zip.stat().st_size:,} bytes)")


def main():
    pack_zip(
        DL_DIR / "VibeRemote-macOS.zip",
        "VibeRemote-macOS",
        [("vibe_remote_mac.py", True), ("start_mac.command", True)],
    )
    pack_zip(
        DL_DIR / "VibeRemote-Windows.zip",
        "VibeRemote-Windows",
        [("vibe_remote_win.py", False), ("start_win.bat", False)],
    )


if __name__ == "__main__":
    main()
