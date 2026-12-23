"""Makes the standalone Harness importable from the service.

The harness stays a separate project that still runs as its own CLI, so it is
put on the import path rather than copied or moved. Everything the service
needs from it is re-exported here, which keeps the coupling in one file.
"""
import sys

from .config import settings

if str(settings.harness_dir) not in sys.path:
    sys.path.insert(0, str(settings.harness_dir))

import agents  # noqa: E402
import runtime as harness_runtime  # noqa: E402
from codebase import CodebaseError, CodebaseKnowledgeBase  # noqa: E402
from permission import ROLE_RANK as HARNESS_ROLE_RANK  # noqa: E402
from tools import TOOL_MAP, execute_tool  # noqa: E402

__all__ = [
    "agents",
    "harness_runtime",
    "CodebaseError",
    "CodebaseKnowledgeBase",
    "HARNESS_ROLE_RANK",
    "TOOL_MAP",
    "execute_tool",
]
