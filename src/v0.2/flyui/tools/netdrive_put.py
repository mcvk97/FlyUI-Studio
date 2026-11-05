"""网盘上传（PUT）执行器。

为什么不用 curl：
    预签名 URL 的 Authorization 头长度常在 1500 字符以上，里面还有 `&`、`=`、`_`、`-`。
    在 bash 里拼这条命令时，任何一处转义或折行出错都会变成
    `403 InvalidAccessKeyId`——看起来像凭证过期，实际是命令被截断。
    这个脚本从 JSON 文件读 URL 与 header，用 urllib 原样发送，不经过 shell。

用法：
    python tools/netdrive_put.py spec.json

spec.json:
    {"url": "...", "file": "D:/path/to/file.html",
     "headers": {"Authorization": "...", "Content-Type": "text/html", ...}}
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def main(path):
    with open(path, "r", encoding="utf-8") as f:
        spec = json.load(f)

    url = spec["url"]
    fp = spec["file"]
    if not os.path.isfile(fp):
        print(json.dumps({"ok": False, "error": f"文件不存在：{fp}"}, ensure_ascii=False))
        return 2

    size = os.path.getsize(fp)
    with open(fp, "rb") as f:
        data = f.read()

    req = urllib.request.Request(url, data=data, method="PUT")
    for k, v in (spec.get("headers") or {}).items():
        # urllib 不接受带换行的 header，预签名头里不该有，有就是复制时断行了
        req.add_header(k, v.replace("\r", "").replace("\n", ""))

    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            print(json.dumps({"ok": True, "http": r.status, "bytes": size},
                             ensure_ascii=False))
            return 0
    except urllib.error.HTTPError as e:
        body = e.read()[:600].decode("utf-8", "replace")
        print(json.dumps({"ok": False, "http": e.code, "body": body,
                          "bytes": size}, ensure_ascii=False))
        return 1
    except Exception as e:                      # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"},
                         ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
