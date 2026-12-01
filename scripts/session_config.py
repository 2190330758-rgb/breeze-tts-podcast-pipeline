"""更新由 Bash 读取的 session.env，保留其他配置。"""

import re
from pathlib import Path


def update_session(path: Path, values: dict[str, str]) -> None:
    source = path if path.is_file() else path.with_suffix(".env.example")
    lines = source.read_text(encoding="utf-8").splitlines()
    for key, value in values.items():
        value = " ".join(value.splitlines())
        escaped = re.sub(r'[\\"$`]', lambda match: chr(92) + match[0], value)
        lines = [line for line in lines if not line.startswith(key + "=")]
        lines.append(f'{key}="{escaped}"')
    temp = path.with_suffix(".env.tmp")
    temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temp.replace(path)
