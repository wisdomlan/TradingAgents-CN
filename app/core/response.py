"""
统一API响应格式工具
"""
from datetime import datetime
from typing import Any, Optional, Dict
from app.utils.timezone import now_tz

try:  # bson 只在连接 MongoDB 的环境里可用
    from bson import ObjectId
    from bson.decimal128 import Decimal128
except Exception:  # pragma: no cover
    ObjectId = None  # type: ignore
    Decimal128 = None  # type: ignore


def jsonable(value: Any) -> Any:
    """把 BSON 等不可序列化类型递归转换为 JSON 安全值。

    只在必要时转换，datetime/Decimal 等交给框架自身的序列化器处理，
    避免改变已有接口的字段语义。
    """
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if ObjectId is not None and isinstance(value, ObjectId):
        return str(value)
    if Decimal128 is not None and isinstance(value, Decimal128):
        return float(value.to_decimal())
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return value


def ok(data: Any = None, message: str = "ok") -> Dict[str, Any]:
    """标准成功响应
    返回结构：{"success": True, "data": data, "message": message, "timestamp": ...}
    """
    return {
        "success": True,
        "data": jsonable(data),
        "message": message,
        "timestamp": now_tz().isoformat()
    }


def fail(message: str = "error", code: int = 500, data: Any = None) -> Dict[str, Any]:
    """标准失败响应（一般错误仍建议用 HTTPException 抛出，此函数用于业务失败场景）"""
    return {
        "success": False,
        "data": jsonable(data),
        "message": message,
        "code": code,
        "timestamp": now_tz().isoformat()
    }
