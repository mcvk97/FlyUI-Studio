# -*- coding: utf-8 -*-
"""
反向用例：用非 3.9 解释器导入 openvsp，取证 ABI 不兼容的真实报错。

期望：失败（`_vsp.pyd` 只导出 python39 的符号，加载时找不到 python39.dll 或初始化失败）。
若这个脚本"成功"，说明存在我们未识别的 ABI 兼容路径，必须重新评估运行时策略。
"""

import os
import sys

VSP_PY_DIR = os.environ.get("VSP_PY_DIR", r"D:\OpenVSP-3.42.3-win64\python")

print("interpreter :", sys.executable)
print("version     :", sys.version.replace("\n", " "))

for sub in ("openvsp", "openvsp_config"):
    sys.path.insert(0, os.path.join(VSP_PY_DIR, sub))

try:
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp
    print("IMPORT_OK", openvsp.GetVSPVersion())
    sys.exit(0)
except BaseException as e:
    print("IMPORT_FAILED", type(e).__name__)
    print(str(e))
    sys.exit(2)
