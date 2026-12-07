#!/usr/bin/env python3
"""构建、签名并安装 dopush（arm64 原生应用 ~/Applications/dopush.app + 全局终端命令 ~/.local/bin/dopush）。"""
import os
import pathlib
import plistlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
APP = DIST / "dopush.app"
INSTALL_APP = pathlib.Path.home() / "Applications" / "dopush.app"
CLI_LINK = pathlib.Path.home() / ".local/bin/dopush"

VERSION = "1.0.2"
BUILD = "3"
BUNDLE_ID = os.environ.get("DOPUSH_BUNDLE_ID", "io.github.taolar.dopush")


def run(args):
    subprocess.run(args, cwd=ROOT, check=True)


def main():
    install_mode = "--install" in sys.argv
    run(["swift", "build", "-c", "release", "--arch", "arm64"])
    bin_dir = pathlib.Path(
        subprocess.check_output(
            ["swift", "build", "-c", "release", "--arch", "arm64", "--show-bin-path"],
            cwd=ROOT,
            text=True,
        ).strip()
    )

    DIST.mkdir(parents=True, exist_ok=True)
    if APP.exists():
        shutil.rmtree(APP)

    macos = APP / "Contents/MacOS"
    resources = APP / "Contents/Resources"
    engine_dst = resources / "engine"
    macos.mkdir(parents=True)
    engine_dst.mkdir(parents=True)

    shutil.copy2(bin_dir / "dopush", macos / "dopush")
    shutil.copy2(ROOT / "Engine/dopush_cli.py", engine_dst / "dopush_cli.py")
    shutil.copy2(ROOT / "Engine/nas_receiver.py", engine_dst / "nas_receiver.py")
    os.chmod(engine_dst / "dopush_cli.py", 0o755)
    os.chmod(engine_dst / "nas_receiver.py", 0o755)

    info = {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleName": "dopush",
        "CFBundleDisplayName": "dopush",
        "CFBundleExecutable": "dopush",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": BUILD,
        "CFBundleIconFile": "AppIcon",
        "LSMinimumSystemVersion": "14.0",
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
        "CFBundleDocumentTypes": [
            {
                "CFBundleTypeName": "Folder",
                "CFBundleTypeRole": "Viewer",
                "LSItemContentTypes": ["public.folder"],
            }
        ],
    }
    with (APP / "Contents/Info.plist").open("wb") as f:
        plistlib.dump(info, f)

    iconset = DIST / "AppIcon.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    run(["swift", str(ROOT / "scripts/generate-icon.swift"), str(iconset)])
    run(["iconutil", "-c", "icns", str(iconset), "-o", str(resources / "AppIcon.icns")])
    shutil.rmtree(iconset, ignore_errors=True)

    run([
        "codesign", "--force", "--sign", "-",
        "--identifier", BUNDLE_ID,
        "--requirements", f'=designated => identifier "{BUNDLE_ID}"',
        str(APP),
    ])
    run(["codesign", "--verify", "--deep", "--strict", str(APP)])

    if install_mode:
        INSTALL_APP.parent.mkdir(parents=True, exist_ok=True)
        if INSTALL_APP.exists():
            shutil.rmtree(INSTALL_APP)
        shutil.copytree(APP, INSTALL_APP, symlinks=True)
        run(["codesign", "--verify", "--deep", "--strict", str(INSTALL_APP)])

        CLI_LINK.parent.mkdir(parents=True, exist_ok=True)
        target = INSTALL_APP / "Contents/Resources/engine/dopush_cli.py"
        if CLI_LINK.exists() or CLI_LINK.is_symlink():
            CLI_LINK.unlink()
        CLI_LINK.symlink_to(target)
        print(f"INSTALLED_APP: {INSTALL_APP}")
        print(f"INSTALLED_CLI: {CLI_LINK} -> {target}")

    print(f"BUILT_APP: {APP}")


if __name__ == "__main__":
    main()
