"""用本机 Ulpiscuit 后端预览这套界面，不改动主项目。

    python -X utf8 -B ulpiscuit-ui/preview.py --port 0

后端照常运行，只是从本文件夹的 static/ 读取页面。
工作区默认建在系统临时目录，模型默认使用离线替身。
"""

import argparse
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="预览 ulpiscuit-ui 界面模块")
    parser.add_argument("--project", type=Path, default=HERE.parent,
                        help="含 moss 包的项目根目录")
    parser.add_argument("--workspace", type=Path,
                        default=Path(tempfile.gettempdir()) / "ulpiscuit-ui-preview" / "界面演示",
                        help="演示工作区文件夹")
    parser.add_argument("--port", default="8765")
    parser.add_argument("--model", default="offline")
    args = parser.parse_args()
    if not (args.project / "moss" / "web.py").is_file():
        parser.exit(1, f"在 {args.project} 中找不到 moss 包，请用 --project 指定项目根目录。\n")

    sys.dont_write_bytecode = True  # 不在主项目里留下 __pycache__
    sys.path.insert(0, str(args.project.resolve()))
    import moss.web

    # web.py 从自身旁边的 static/ 读取页面文件，这里改为本模块的 static/。
    moss.web.__file__ = str(HERE / "web.py")
    from moss.__main__ import main as moss_main

    return moss_main(["serve", "--workspace", str(args.workspace),
                      "--port", args.port, "--model", args.model])


if __name__ == "__main__":
    raise SystemExit(main())
