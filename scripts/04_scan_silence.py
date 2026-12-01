#!/usr/bin/env python3
"""从仓库运行与生成流程相同的静音扫描器。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "patch"))
from scan_silence import main


if __name__ == "__main__":
    sys.exit(main())
