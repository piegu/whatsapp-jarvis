#!/usr/bin/env python3
"""Layer -1 media security gate: antivirus + real-type validation (magic bytes)
+ encrypted-archive rejection.

Run on the ORIGINAL inbound file BEFORE any parser touches it (no extraction,
no archive, no wiki ingestion on an unscanned file).

Checks, in order:
1. Hard size cap (DoS guard before parsers run).
2. Real MIME type (libmagic / `file --mime-type`) vs a DENYLIST of dangerous
   types (executables, shared libs, DOS binaries, scripts). Content-based,
   so a renamed `.pdf` that is really an executable is caught.
3. Encrypted archives (zip/rar/7z password-protected): ClamAV cannot inspect
   their content, so they are an easy bypass -> rejected outright.
4. Antivirus (ClamAV `clamdscan` via the `clamav-daemon` socket, local
   signatures auto-updated by freshclam).
   Deterministic -> fail-CLOSED: any malware verdict rejects the file.

Prints ONE JSON line:
    {"ok": true|false, "stage": "av"|"type"|"size"|"encrypted", "detail":
     "...", "latency_ms": N}
Exit code is always 0 when a verdict was produced (the caller reads the JSON);
exit 1 only on wrong usage.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

CONFIG_DEFAULTS = {
    "max_inbound_mb": 100,
    "av_timeout_s": 180,
}

DENYLIST_MIMES = {
    "application/x-executable",
    "application/x-dosexec",
    "application/x-sharedlib",
    "application/x-elf",
    "application/x-mach-binary",
    "text/x-shellscript",
    "application/x-bat",
}

REAL_MIME_SYMLINKS = {
    # libmagic reports these aliases; normalize before the denylist check
    "application/x-pie-executable": "application/x-executable",
    "application/octet-stream": "",  # ambiguous: not rejected by itself
}

ARCHIVE_MIMES = {
    "application/zip",
    "application/x-zip-compressed",
    "application/x-7z-compressed",
    "application/x-rar",
    "application/x-rar-compressed",
    "application/vnd.rar",
}


def real_mime(path):
    out = subprocess.run(
        ["file", "--mime-type", "-b", str(path)],
        capture_output=True, text=True, timeout=30)
    mime = (out.stdout or "").strip()
    return REAL_MIME_SYMLINKS.get(mime, mime)


def encrypted_archive(path, mime):
    """True when the archive (or ANY member) is password-protected/encrypted.

    zip: python stdlib (flag_bits + decrypt probe). rar/7z: `7z l -slt`
    (Encrypted = +). If the type-specific tool cannot decide, the check is
    inconclusive (returns None) and the flow stays fail-open for this check.
    """
    try:
        if mime in ("application/zip", "application/x-zip-compressed"):
            import zipfile
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    if info.flag_bits & 0x1:
                        return True
                    # decrypt probe: catches header-encryption edge cases
                    try:
                        with z.open(info) as f:
                            f.read(16)
                    except RuntimeError:
                        return True
                    except Exception:
                        continue
            return False
        if mime in ("application/x-7z-compressed", "application/x-rar",
                    "application/x-rar-compressed", "application/vnd.rar"):
            out = subprocess.run(
                ["7z", "l", "-slt", str(path)],
                capture_output=True, text=True, timeout=60)
            listing = (out.stdout or "") + (out.stderr or "")
            if "Encrypted = +" in listing:
                return True
            if out.returncode != 0:
                # Cannot even list the archive (e.g. encrypted headers):
                # treat as unverifiable -> reject (fail-closed).
                return True
            return False
    except Exception:
        return None  # inconclusive -> fail-open for this check
    return None


def av_scan(path, timeout_s):
    out = subprocess.run(
        ["clamdscan", "--no-summary", "--infected", str(path)],
        capture_output=True, text=True, timeout=timeout_s)
    text = (out.stdout or "") + (out.stderr or "")
    # clamdscan exit codes: 0 = clean, 1 = infected, 2 = error
    if out.returncode == 0:
        return {"ok": True, "stage": "av", "detail": "clean"}
    if out.returncode == 1:
        found = [ln for ln in text.splitlines() if "FOUND" in ln]
        return {"ok": False, "stage": "av",
                "detail": f"malware: {found[0][:120] if found else 'infected'}"}
    return {"ok": False, "stage": "av",
            "detail": f"av error (fail-closed): {text.strip()[:150]}"}


def main():
    t0 = time.time()
    if len(sys.argv) < 2:
        print("Usage: python3 scan_file.py <file_path> [--max-mb N]", file=sys.stderr)
        sys.exit(1)
    path = Path(sys.argv[1])
    max_mb = CONFIG_DEFAULTS["max_inbound_mb"]
    if "--max-mb" in sys.argv:
        max_mb = float(sys.argv[sys.argv.index("--max-mb") + 1])

    if not path.is_file():
        print(json.dumps({"ok": False, "stage": "existence",
                          "detail": "file not found",
                          "latency_ms": int((time.time() - t0) * 1000)}))
        return

    size_mb = path.stat().st_size / (1024 * 1024)
    if size_mb > max_mb:
        print(json.dumps({"ok": False, "stage": "size",
                          "detail": f"{size_mb:.1f} MB > {max_mb} MB cap",
                          "latency_ms": int((time.time() - t0) * 1000)}))
        return

    mime = real_mime(path)
    if mime in DENYLIST_MIMES:
        print(json.dumps({"ok": False, "stage": "type",
                          "detail": f"dangerous real type: {mime}",
                          "latency_ms": int((time.time() - t0) * 1000)}))
        return

    if mime in ARCHIVE_MIMES:
        enc = encrypted_archive(path, mime)
        if enc:
            print(json.dumps({"ok": False, "stage": "encrypted",
                              "detail": f"password-protected {mime} archive: "
                                        f"content cannot be inspected",
                              "latency_ms": int((time.time() - t0) * 1000)}))
            return

    verdict = av_scan(path, CONFIG_DEFAULTS["av_timeout_s"])
    verdict["real_mime"] = mime
    verdict["latency_ms"] = int((time.time() - t0) * 1000)
    print(json.dumps(verdict))


if __name__ == "__main__":
    main()
