"""Path policy: every local path is allowed except cloud storage, network volumes and secrets.

Paths are resolved (symlinks followed) before checking, so ~/Google Drive -> ~/Library/CloudStorage/... is blocked.
"""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path


class ToolDenied(PermissionError):
    pass


def _exp(p: str) -> Path:
    return Path(os.path.expanduser(p))


def _real(p: Path) -> Path:
    try:
        return p.resolve(strict=False)
    except (OSError, RuntimeError):
        return p.absolute()


def _under(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


class PathPolicy:
    def __init__(self, tcfg):
        self.allowed = [_real(_exp(r)) for r in getattr(tcfg, "allowed_roots", ["/"])]
        self.cloud = [_real(_exp(r)) for r in getattr(tcfg, "cloud_roots", [])]
        self.cloud += [_exp(r).absolute() for r in getattr(tcfg, "cloud_roots", [])]  # unresolved too
        if getattr(tcfg, "block_network_volumes", True):
            self.cloud += self._network_mounts()
        self.secrets = [_real(_exp(r)) for r in getattr(tcfg, "secret_paths", [])]
        self.secret_raw = list(getattr(tcfg, "secret_paths", []))
        self.secret_names = list(getattr(tcfg, "secret_name_patterns", []))
        self.no_write = [_real(_exp(r)) for r in getattr(tcfg, "no_write_roots", [])]

    @staticmethod
    def _network_mounts() -> list[Path]:
        try:
            import psutil
            net = {"smbfs", "afpfs", "nfs", "webdav", "cifs", "ftp", "macfuse", "osxfuse"}
            return [Path(p.mountpoint) for p in psutil.disk_partitions(all=True) if p.fstype.lower() in net]
        except Exception:
            return []

    # ---- checks ---------------------------------------------------------------
    def is_cloud(self, path: str | Path) -> bool:
        raw = _exp(str(path)).absolute()
        real = _real(raw)
        lowered = str(real).lower()
        if "/library/cloudstorage/" in lowered + "/" or "/mobile documents/" in lowered + "/":
            return True
        return any(_under(real, c) or _under(raw, c) for c in self.cloud)

    def is_secret(self, path: str | Path) -> bool:
        real = _real(_exp(str(path)))
        if any(_under(real, s) for s in self.secrets):
            return True
        return any(fnmatch.fnmatch(part, pat) for part in real.parts for pat in self.secret_names)

    def check_read(self, path: str | Path) -> Path:
        if not str(path).strip():
            raise ToolDenied("path kosong")
        real = _real(_exp(str(path)))
        if self.is_cloud(path):
            raise ToolDenied(f"{path} tersimpan di cloud (iCloud/Google Drive/dll). Master melarang Inem menyentuh file cloud")
        if self.is_secret(path):
            raise ToolDenied(f"{path} berisi data rahasia (kunci/kata sandi) yang diblokir di config")
        if not any(_under(real, a) for a in self.allowed):
            raise ToolDenied(f"{path} di luar folder yang diizinkan")
        return real

    def check_write(self, path: str | Path) -> Path:
        real = self.check_read(path)
        if any(_under(real, r) for r in self.no_write):
            raise ToolDenied(f"{real} adalah folder sistem yang tidak boleh diubah")
        if real == Path.home() or real == Path("/"):
            raise ToolDenied(f"{real} terlalu penting untuk diubah")
        return real

    def mentions_blocked(self, text: str) -> str | None:
        """For shell commands: return a reason if the text names a cloud or secret location."""
        low = text.lower().replace("\\ ", " ")
        for tok in re.findall(r"(?:~|/|\$HOME)[^\s'\"|;&<>]*", text.replace("\\ ", "\u00a0")):
            cand = tok.replace("\u00a0", " ").replace("$HOME", "~")
            if self.is_cloud(cand):
                return "perintah ini menyebut lokasi cloud"
        for marker in ("cloudstorage", "mobile documents", "google drive", "googledrive", "icloud", "dropbox",
                       "onedrive", "clouddocs", "my drive"):
            if marker in low:
                return "perintah ini menyebut lokasi cloud"
        for raw, real in zip(self.secret_raw, self.secrets):
            forms = {raw, os.path.expanduser(raw), str(real), raw.replace("~", "$HOME")}
            if any(f.lower() in low for f in forms):
                return f"perintah ini menyebut lokasi rahasia ({raw})"
        for tok in text.replace("'", " ").replace('"', " ").split():
            base = Path(tok).name
            if any(fnmatch.fnmatch(base, pat) for pat in self.secret_names):
                return f"perintah ini menyebut file rahasia ({base})"
        return None
