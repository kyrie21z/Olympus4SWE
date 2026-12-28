#!/usr/bin/env python3
"""Bind Microsoft YaHei as the East Asian theme font in a PPTX archive."""

from __future__ import annotations

import os
import re
import sys
import zipfile


def patch_ea_font(src: str, ea_font: str = "Microsoft YaHei") -> None:
    tmp = f"{src}.tmp"
    with zipfile.ZipFile(src, "r") as zi, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for item in zi.infolist():
            data = zi.read(item.filename)
            if item.filename == "ppt/theme/theme1.xml":
                text = data.decode("utf-8")
                text = text.replace('<a:ea typeface=""/>', f'<a:ea typeface="{ea_font}"/>')
                text = re.sub(
                    r'<a:font script="Hans" typeface="[^"]*"/>',
                    f'<a:font script="Hans" typeface="{ea_font}"/>',
                    text,
                )
                data = text.encode("utf-8")
            zo.writestr(item, data)
    os.replace(tmp, src)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: eafont.py <path-to-pptx> [ea-font]")
    patch_ea_font(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "Microsoft YaHei")
    print("ea font bound:", sys.argv[2] if len(sys.argv) > 2 else "Microsoft YaHei")
