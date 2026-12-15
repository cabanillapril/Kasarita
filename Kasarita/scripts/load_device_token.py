import os
from pathlib import Path

Import("env")

TOKEN_NAME = "KASARITA_DEVICE_TOKEN"


def read_backend_token(project_dir):
    env_file = project_dir / "backend" / ".env"
    if not env_file.is_file():
        return ""

    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if key != TOKEN_NAME:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        return value
    return ""


project_dir = Path(env.subst("$PROJECT_DIR"))
build_dir = Path(env.subst("$BUILD_DIR"))
device_token = os.getenv(TOKEN_NAME) or read_backend_token(project_dir)

build_dir.mkdir(parents=True, exist_ok=True)
header = build_dir / "kasarita_device_config.h"
if device_token:
    escaped_token = device_token.replace("\\", "\\\\").replace('"', '\\"')
    header.write_text(
        "#pragma once\n#define {} \"{}\"\n".format(TOKEN_NAME, escaped_token),
        encoding="utf-8",
    )
    env.Append(CPPPATH=[str(build_dir)])
else:
    header.write_text("#pragma once\n#define {} \"\"\n".format(TOKEN_NAME), encoding="utf-8")
    print(
        "WARNING: KASARITA_DEVICE_TOKEN is unset; the firmware will authenticate "
        "only with its RFID session token."
    )
