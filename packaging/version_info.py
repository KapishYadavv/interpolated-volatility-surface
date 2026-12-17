"""Writes the Windows version resource PyInstaller embeds in the .exe."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
version = re.search(r'__version__ = "([^"]+)"', (ROOT / "ivsurface" / "__init__.py").read_text()).group(1)
parts = (version.split(".") + ["0"] * 4)[:4]
tup = ", ".join(str(int(p)) for p in parts)

TEMPLATE = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({tup}), prodvers=({tup}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Kapish Yadav'),
      StringStruct('FileDescription', 'IV Surface Studio'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'IVSurfaceStudio'),
      StringStruct('LegalCopyright', 'MIT License. Copyright (c) 2025 Kapish Yadav'),
      StringStruct('OriginalFilename', 'IVSurfaceStudio.exe'),
      StringStruct('ProductName', 'IV Surface Studio'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""

out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build" / "version_info.txt"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(TEMPLATE, encoding="utf-8")
print(out)
