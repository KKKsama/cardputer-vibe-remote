#!/usr/bin/env python3
"""构建符合 M5Stack CardputerZero 官方商店规范的标准 Debian .deb 安装包。"""
import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
META = json.loads((ROOT / "app-builder.json").read_text(encoding="utf-8"))
PKG = META["package_name"]
VER = META["version"]
APP_NAME = META["app_name"]
BIN_NAME = META["bin_name"]

BUILD_DIR = ROOT / "build"
STAGE = BUILD_DIR / f"{PKG}_{VER}_all"
OUT_DEB = BUILD_DIR / f"{PKG}_{VER}_all.deb"


def main():
    # 先确保双端 downloads/*.zip 与当前源码同步
    subprocess.run(["python3", str(ROOT / "scripts" / "build_zips.py")], check=True)

    if STAGE.exists():
        shutil.rmtree(STAGE)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    debian_dir = STAGE / "DEBIAN"
    app_dir = STAGE / "usr" / "share" / "APPLaunch" / "apps" / PKG
    bin_dir = STAGE / "usr" / "share" / "APPLaunch" / "bin"
    desktop_dir = STAGE / "usr" / "share" / "APPLaunch" / "applications"
    img_dir = STAGE / "usr" / "share" / "APPLaunch" / "share" / "images"

    for d in (debian_dir, app_dir / "assets", app_dir / "downloads", bin_dir, desktop_dir, img_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. 复制主程序、二维码模块、图片素材与双端下载包
    shutil.copy2(ROOT / "vibe_remote_zero.py", app_dir / "vibe_remote_zero.py")
    os.chmod(app_dir / "vibe_remote_zero.py", 0o755)
    shutil.copy2(ROOT / "qr_mini.py", app_dir / "qr_mini.py")
    for png in (ROOT / "assets").glob("*.png"):
        shutil.copy2(png, app_dir / "assets" / png.name)
    for zp in (ROOT / "downloads").glob("*.zip"):
        shutil.copy2(zp, app_dir / "downloads" / zp.name)

    # 2. 唯一文件名图标（防共享目录冲突）
    shutil.copy2(ROOT / "packaging" / "icon.png", img_dir / f"{PKG}.png")

    # 3. APPLaunch 启动包装脚本（非 root 普通用户执行）
    launcher = bin_dir / BIN_NAME
    launcher.write_text(
        f"#!/bin/sh\nexec /usr/bin/python3 /usr/share/APPLaunch/apps/{PKG}/vibe_remote_zero.py \"$@\"\n",
        encoding="utf-8",
    )
    os.chmod(launcher, 0o755)

    # 4. 必填 .desktop 桌面入口
    (desktop_dir / f"{PKG}.desktop").write_text(
        f"[Desktop Entry]\n"
        f"Name={APP_NAME}\n"
        f"Exec=/usr/share/APPLaunch/bin/{BIN_NAME}\n"
        f"Terminal=false\n"
        f"Icon=share/images/{PKG}.png\n"
        f"Type=Application\n",
        encoding="utf-8",
    )

    # 5. DEBIAN/control & postinst（声明全部运行依赖，并确保普通用户具备 video/input 组权限）
    (debian_dir / "control").write_text(
        f"Package: {PKG}\n"
        f"Version: {VER}\n"
        f"Section: utils\n"
        f"Priority: optional\n"
        f"Architecture: all\n"
        f"Maintainer: penn <KKKsama@users.noreply.github.com>\n"
        f"Depends: python3, python3-pil (>= 8.2.0), python3-evdev, iproute2, pipewire-bin, fonts-noto-cjk | fonts-wqy-microhei\n"
        f"Description: {META['store']['summary']}\n"
        f" Pocket AI voice remote, vertical gyro air mouse and wireless keyboard\n"
        f" controller for macOS and Windows.\n",
        encoding="utf-8",
    )

    postinst = debian_dir / "postinst"
    postinst.write_text(
        "#!/bin/sh\n"
        "set -e\n"
        "for u in pi penn; do\n"
        "  if id \"$u\" >/dev/null 2>&1; then\n"
        "    usermod -aG video \"$u\" 2>/dev/null || true\n"
        "    usermod -aG input \"$u\" 2>/dev/null || true\n"
        "  fi\n"
        "done\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(postinst, 0o755)

    if shutil.which("dpkg-deb"):
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(STAGE), str(OUT_DEB)], check=True)
        print(f"[OK] Built {OUT_DEB} ({OUT_DEB.stat().st_size:,} bytes)")
    else:
        print(f"[INFO] 暂未检测到本地 dpkg-deb，已在 {STAGE} 准备好完整包目录，可在 Debian/掌机上执行 dpkg-deb --build --root-owner-group")


if __name__ == "__main__":
    main()
