"""Konwersje przez LibreOffice uruchamiany lokalnie, bez okna (opcjonalne)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from ..jobs import UserError


def convert(soffice: str, src: Path, out_dir: Path, target: str, profile_dir: Path, timeout: int = 300) -> Path:
    """target: np. 'pdf', 'xlsx'. Kazde zadanie ma wlasny profil LibreOffice (rownolegle uruchomienia)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [soffice, f"-env:UserInstallation={profile_dir.resolve().as_uri()}", "--headless", "--nologo",
           "--norestore", "--nodefault", "--nolockcheck", "--convert-to", target, "--outdir", str(out_dir),
           str(src)]
    try:
        subprocess.run(cmd, check=True, timeout=timeout, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise UserError(f"Konwersja {src.name} trwała zbyt długo i została przerwana.") from None
    except (subprocess.CalledProcessError, OSError):
        raise UserError(f"LibreOffice nie mógł przekonwertować pliku {src.name}.") from None
    result = out_dir / (src.stem + "." + target.split(":")[0])
    if not result.exists():
        raise UserError(f"LibreOffice nie mógł przekonwertować pliku {src.name}.")
    return result
