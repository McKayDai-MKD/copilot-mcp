"""copilot-mcp —— 一个只能看到「你登录后本来就能看到的东西」的助手。

零第三方依赖，纯标准库。设计说明见 README。
"""

from .gateway import CallResult, Copilot, PendingAction
from .repo import Identity, Repository
from .tools import ToolError, build_tools, tool_manifest

__all__ = [
    "Copilot", "CallResult", "PendingAction",
    "Identity", "Repository",
    "ToolError", "build_tools", "tool_manifest",
]
__version__ = "0.1.0"
