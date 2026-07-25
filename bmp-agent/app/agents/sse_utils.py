"""SSE（Server-Sent Events）工具函数。

所有 Agent 的 process_stream 实现共用此模块，
避免在多个文件中重复定义 _sse_json。
"""

import json
from typing import Any


def sse_json(payload: dict[str, Any]) -> str:
    """将 payload 序列化为标准 SSE data 行（以两个换行结尾）。

    格式：``data: <json>\\n\\n``
    """
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
