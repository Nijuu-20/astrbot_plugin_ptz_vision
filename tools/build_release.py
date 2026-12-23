"""Produce a reproducible plugin ZIP from a fixed allow-list of public files."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_ptz_vision"
FILES = (
    ".astrbot-plugin/i18n/zh-CN.json",
    "LICENSE",
    "README.md",
    "__init__.py",
    "_conf_schema.json",
    "activity.py",
    "camera.py",
    "check_camera.py",
    "companion.py",
    "controller.py",
    "dashboard.py",
    "device.py",
    "docs/decisions.md",
    "docs/hardware.md",
    "docs/verification.md",
    "frame_worker.py",
    "main.py",
    "metadata.yaml",
    "pair.py",
    "people.py",
    "presets.py",
    "requirements.txt",
    "views/camera/app.js",
    "views/camera/index.html",
    "views/camera/style.css",
    "vision.py",
)


def collect() -> dict[str, bytes]:
    """Read only the release files and reject local bindings in default settings."""
    contents = {}
    for name in FILES:
        path = ROOT / name
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError(f"Missing or linked release file: {name}")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        text = data.decode("utf-8")
        if name.endswith(".py"):
            compile(text, name, "exec")
        if name.endswith(".json"):
            json.loads(text)
        contents[name] = data
    defaults = json.loads(contents["_conf_schema.json"])
    for key in (
        "platform_id",
        "bot_id",
        "owner_id",
        "persona_id",
        "provider_id",
        "view_hint",
    ):
        if defaults[key]["default"] != "":
            raise ValueError(f"Local field must be empty: {key}")
    for key in (
        "enabled",
        "idle_enabled",
        "share_interesting",
        "people_enabled",
        "same_city_fallback",
        "return_boost",
    ):
        if defaults[key]["default"] is not False:
            raise ValueError(f"Default must be disabled: {key}")
    if f"name: {NAME}\n".encode() not in contents["metadata.yaml"]:
        raise ValueError("Package and manifest name differ")
    version = re.search(
        rb"^version: ([0-9]+\.[0-9]+\.[0-9]+)$", contents["metadata.yaml"], re.M
    )
    if not version or not re.search(
        rb'@register\(\s*PLUGIN_ID,[^)]*"' + re.escape(version[1]) + rb'"\s*,?\s*\)',
        contents["main.py"],
    ):
        raise ValueError("Plugin registration must match the manifest version")
    return contents


def build() -> Path:
    """Write a clean ZIP and checksum in dist, without reading any pairing or bot data."""
    contents = collect()
    match = re.search(
        rb"^version: ([0-9]+\.[0-9]+\.[0-9]+)$", contents["metadata.yaml"], re.M
    )
    if not match:
        raise ValueError("Missing release version")
    dest = ROOT / "dist" / f"{NAME}-{match[1].decode()}.zip"
    dest.parent.mkdir(exist_ok=True)
    with ZipFile(dest, "w") as archive:
        for name, body in contents.items():
            member = ZipInfo(f"{NAME}/{name}", date_time=(2026, 12, 23, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, body, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(dest) as archive:
        if archive.testzip() is not None or archive.namelist() != [
            f"{NAME}/{name}" for name in contents
        ]:
            raise ValueError("Unexpected archive structure")
        for name, body in contents.items():
            if archive.read(f"{NAME}/{name}") != body:
                raise ValueError(f"Invalid ZIP member: {name}")
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    dest.with_suffix(".zip.sha256").write_text(
        f"{digest}  {dest.name}\n", encoding="ascii", newline="\n"
    )
    print(f"Verified {len(contents)} files in {dest.name}\nSHA-256 {digest}")
    return dest


if __name__ == "__main__":
    build()
