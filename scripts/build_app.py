"""Build "Mbak Inem.app" (menu bar app) from this project.

    .venv/bin/python scripts/build_app.py            # -> dist/Mbak Inem.app
    .venv/bin/python scripts/build_app.py --install  # also copy it to ~/Applications
    .venv/bin/python scripts/build_app.py --calendar --install  # only the calendar helper (see inem/tools/mac_calendar.py)

The bundle is a tiny native launcher (compiled here with clang) that starts
`.venv/bin/python -m inem --menubar` from this folder as its child process, so macOS asks for the
microphone and automation permissions in the name of "Mbak Inem" (with the reasons in Info.plist).
The code stays in the project folder; rebuild after moving the folder. Signed ad hoc, never uploaded.
"""
from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from inem.config import expand, load_config  # noqa: E402

BUNDLE_ID = "local.mbakinem"
EXE = "MbakInem"

LAUNCHER_C = r"""
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef LAUNCH_MODULE
#define LAUNCH_MODULE "inem"
#endif
#ifndef LAUNCH_FLAG
#define LAUNCH_FLAG "--menubar"
#endif
#ifndef LAUNCH_LOG
#define LAUNCH_LOG "menubar.log"
#endif

extern char **environ;
static pid_t child = 0;
static void forward(int sig) { if (child > 0) kill(child, sig); }

int main(int argc, char **argv) {
    char exe[PATH_MAX], real[PATH_MAX];
    uint32_t n = sizeof exe;
    if (_NSGetExecutablePath(exe, &n) == 0 && realpath(exe, real)) {
        for (int i = 0; i < 3; i++) { char *p = strrchr(real, '/'); if (p) *p = 0; }  /* .../Mbak Inem.app */
        setenv("INEM_APP_PATH", real, 1);
    }
    setenv("PYTHONUNBUFFERED", "1", 1);
    if (chdir(PROJECT_ROOT) != 0) { perror("chdir " PROJECT_ROOT); return 2; }
    mkdir(PROJECT_ROOT "/logs", 0755);
    int log = open(PROJECT_ROOT "/logs/" LAUNCH_LOG, O_WRONLY | O_CREAT | O_APPEND, 0644);
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    if (log >= 0) { posix_spawn_file_actions_adddup2(&fa, log, 1); posix_spawn_file_actions_adddup2(&fa, log, 2); }
    char *args[64] = {PYTHON, "-m", LAUNCH_MODULE, LAUNCH_FLAG};
    int k = LAUNCH_FLAG[0] ? 4 : 3;
    for (int i = 1; i < argc && k < 63; i++)  /* pass through e.g. --text / --no-tts (open --args ...) */
        if (strncmp(argv[i], "-psn", 4) != 0) args[k++] = argv[i];
    args[k] = NULL;
    signal(SIGTERM, forward); signal(SIGINT, forward); signal(SIGHUP, forward);
    if (posix_spawn(&child, PYTHON, &fa, NULL, args, environ) != 0) { perror("spawn " PYTHON); return 3; }
    int st = 0;
    while (waitpid(child, &st, 0) < 0 && errno == EINTR) {}
    return WIFEXITED(st) ? WEXITSTATUS(st) : 1;
}
"""


def info_plist(version: str = "0.5.0") -> dict:
    return {
        "CFBundleName": "Mbak Inem", "CFBundleDisplayName": "Mbak Inem", "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": EXE, "CFBundleIconFile": "Inem", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version, "CFBundleVersion": version, "LSMinimumSystemVersion": "13.0",
        "LSUIElement": True,  # menu bar only, no Dock icon
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "Mbak Inem mendengarkan panggilan “Mbak Inem” dan perintah suara Master. "
                                        "Semua suara diproses di Mac ini dan tidak dikirim ke mana pun.",
        "NSAppleEventsUsageDescription": "Mbak Inem membuka atau menutup aplikasi dan membuat catatan/pengingat "
                                         "(On My Mac) hanya atas perintah Master.",
    }


# The calendar helper: its own small app with its own Calendar permission, so Mbak Inem.app is never rebuilt for it
# (signed ad hoc, a rebuilt Mbak Inem.app would lose its Accessibility / microphone / screen permissions).
CAL_NAME, CAL_ID, CAL_EXE = "Mbak Inem Kalender", "local.mbakinem.calendar", "MbakInemKalender"
CAL_WHY = ("Mbak Inem membacakan jadwal Master dan menambahkan acara ke Kalender hanya atas perintah Master. "
           "Semua di Mac ini, tidak dikirim ke mana pun.")


def calendar_plist(version: str = "0.1.0") -> dict:
    return {
        "CFBundleName": CAL_NAME, "CFBundleDisplayName": CAL_NAME, "CFBundleIdentifier": CAL_ID,
        "CFBundleExecutable": CAL_EXE, "CFBundleIconFile": "Inem", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version, "CFBundleVersion": version, "LSMinimumSystemVersion": "14.0",
        "LSUIElement": True,  # no Dock icon, no menu: it runs for a second and quits
        "NSCalendarsFullAccessUsageDescription": CAL_WHY,
        "NSCalendarsUsageDescription": CAL_WHY,
    }


def build(out_dir: Path, root: Path = ROOT, python: Path | None = None, sign: bool = True,
          calendar: bool = False) -> Path:
    cfg = load_config()
    gen = expand(cfg.avatar.generated_dir)
    icns = gen / "Inem.icns"
    if not icns.exists():
        subprocess.run([sys.executable, str(root / "scripts" / "build_avatar.py")], check=False)
    python = python or (root / ".venv" / "bin" / "python")
    name, bid, exe = (CAL_NAME, CAL_ID, CAL_EXE) if calendar else ("Mbak Inem", BUNDLE_ID, EXE)
    app = out_dir / f"{name}.app"
    if app.exists():
        shutil.rmtree(app)
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources").mkdir(parents=True)
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump(calendar_plist() if calendar else info_plist(), f)
    (app / "Contents" / "PkgInfo").write_text("APPL????")
    if icns.exists():
        shutil.copy2(icns, app / "Contents" / "Resources" / "Inem.icns")
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "launcher.c"
        src.write_text(LAUNCHER_C)
        extra = ['-DLAUNCH_MODULE="inem.tools.mac_calendar"', '-DLAUNCH_FLAG=""',
                 '-DLAUNCH_LOG="calendar-helper.log"'] if calendar else []
        subprocess.run(["clang", "-O2", "-Wall", "-mmacosx-version-min=13.0",
                        f'-DPROJECT_ROOT="{root}"', f'-DPYTHON="{python}"', *extra,
                        "-o", str(app / "Contents" / "MacOS" / exe), str(src)], check=True)
    if sign:
        subprocess.run(["codesign", "--force", "--sign", "-", "--identifier", bid, str(app)],
                       check=True, capture_output=True)
    return app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true", help="copy to ~/Applications")
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--calendar", action="store_true",
                    help='build only the calendar helper "Mbak Inem Kalender.app" (Mbak Inem.app is left alone)')
    a = ap.parse_args(argv)
    app = build(Path(a.out), calendar=a.calendar)
    print(f"Built {app}")
    if a.install:
        dest = Path.home() / "Applications" / app.name
        dest.parent.mkdir(exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(app, dest, symlinks=True)
        print(f"Installed {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
