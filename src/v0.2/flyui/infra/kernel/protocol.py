"""内核进程通信协议（宿主侧与 worker 侧共用）。

设计约束：
1. **两侧解释器不同**（宿主 3.13 / 内核 3.9），只能走字节流，不能共享对象。
2. **一行一条 JSON**，以 \\n 结尾。OpenVSP 的 C++ 层会往 stdout 打错误码，
   worker 启动后会把 fd 1 重定向到 stderr，协议专用一个复制出来的句柄。
3. 每条请求带自增 id，响应原样带回；宿主据此配对，避免串包。

本模块不依赖任何第三方库，两侧都能导入。
"""

from __future__ import annotations

import json

PROTO_VERSION = 1

# ---- 命令字 ----
CMD_PING = "ping"          # 握手：确认内核活着、版本对得上
CMD_BUILD = "build"        # 建模 + 分析 + 导出网格
CMD_MASSPROP = "massprop"  # 建模 + MassProp（质量/体积/惯量）
CMD_CLEARANCE = "clearance"  # 逐对最小间距（ComputeMinClearanceDistance）
CMD_EXPORT = "export"      # 整机建模 → 写 .vsp3（派生物）
CMD_IMPORT = "import"      # 读 .vsp3 → 中性几何描述（供上层反解）
CMD_MEASURE = "measure"    # 读 .vsp3 → 逐件体积（模板验收的基准量）
CMD_SHUTDOWN = "shutdown"  # 主动退出（正常关闭时用）

# ---- 错误码 ----
E_KERNEL_TIMEOUT = "E_KERNEL_TIMEOUT"      # 调用超时
E_KERNEL_CRASH = "E_KERNEL_CRASH"          # 子进程异常退出
E_KERNEL_PROTOCOL = "E_KERNEL_PROTOCOL"    # 返回内容不符合协议
E_KERNEL_GEOM = "E_KERNEL_GEOM"            # 建模失败（OpenVSP 侧）
E_BACKEND_UNAVAILABLE = "E_BACKEND_UNAVAILABLE"  # 内核不可用（未安装/导入失败）


def dumps(obj) -> bytes:
    """序列化成一行 UTF-8 字节串。ensure_ascii=False 让中文原样过管道。"""
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def loads(line):
    """解析一行；失败返回 None 由调用方决定怎么报。"""
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = line.strip()
    if not line:
        return None
    try:
        return json.loads(line)
    except ValueError:
        return None


def request(req_id, cmd, **payload):
    msg = {"v": PROTO_VERSION, "id": req_id, "cmd": cmd}
    msg.update(payload)
    return msg


def ok(req_id, result=None):
    return {"v": PROTO_VERSION, "id": req_id, "ok": True, "result": result or {}}


def fail(req_id, code, message, fix="", detail=None):
    return {"v": PROTO_VERSION, "id": req_id, "ok": False,
            "error": {"code": code, "message": message, "fix": fix,
                      "detail": detail or {}}}
