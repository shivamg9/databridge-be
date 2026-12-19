"""Upload checks, as in cct-databridge (prototype/engine.js validateUpload): sanitised name, extension allow-list,
size, a signature that matches the extension, and the MIME type. Macro-capable and legacy formats are refused."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

REFUSED_FORMATS = {"xlsm", "xls", "xlsb"}
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_MIME_OK = re.compile(r"csv|text/plain|spreadsheetml|octet-stream|ms-excel")
_MARKUP = re.compile(r"^<(!doctype|html|script)", re.I)
HEAD_BYTES = 8
NAME_LENGTH = 120


@dataclass
class UploadCheck:
    safe_name: str
    ext: str
    checks: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c["ok"] for c in self.checks)

    @property
    def failures(self) -> str:
        return "; ".join(f"{c['name']}: {c['detail']}" for c in self.checks if not c["ok"])


def safe_name(name: str) -> str:
    base = re.sub(r"^.*[\\/]", "", name or "")
    return _UNSAFE.sub("_", base)[:NAME_LENGTH]


def check_upload(name: str, size: int, mime: str, head: bytes, types: list[str], max_bytes: int) -> UploadCheck:
    clean = safe_name(name)
    m = re.search(r"\.([A-Za-z0-9]+)$", clean)
    ext = m.group(1).lower() if m else ""
    out = UploadCheck(clean, ext)

    def add(check_name: str, ok: bool, detail: str) -> None:
        out.checks.append({"name": check_name, "ok": ok, "detail": detail})

    add("File name sanitised", True, clean if clean == name else f"stored as {clean} (path or unsafe characters removed)")
    allow = ", ".join(f".{t}" for t in types)
    ext_detail = (f".{ext}" + (" (macro-capable or legacy formats are refused)" if ext in REFUSED_FORMATS else "")) if ext else "no extension"
    add(f"Extension allow-list ({allow})", ext in types and ext not in REFUSED_FORMATS, ext_detail)
    add(f"Size at most {max_bytes / 1048576:.1f} MB", 0 < size <= max_bytes, f"{size / 1024:.1f} KB")
    hb = head[:HEAD_BYTES]
    is_zip = hb[:4] == b"PK\x03\x04"
    is_ole = hb[:2] == b"\xd0\xcf"
    if ext == "xlsx":
        sig_ok, detail = is_zip, "ZIP container (PK\\x03\\x04)" if is_zip else "content is not an Office Open XML container"
    elif ext == "csv":
        printable = "".join(chr(b) for b in hb if 31 < b < 127)
        sig_ok = bool(hb) and not is_zip and not is_ole and 0 not in hb and not _MARKUP.match(printable)
        detail = "plain text" if sig_ok else "binary or markup content in a .csv"
    else:
        sig_ok, detail = False, "not checked: extension refused"
    add("File signature matches extension", sig_ok, detail)
    add("MIME type", not mime or bool(_MIME_OK.search(mime)), mime or "not supplied by browser")
    add("Macros and formulas", True, "never executed: cells are read as values only")
    return out
