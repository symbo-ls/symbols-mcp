"""symbols_mcp.core — the Symbols MCP tools as a Python library.

Import this from a script to audit, convert and manage projects, and filter
the results in code before printing what matters. It does not start or
import the MCP server.

    from symbols_mcp import core
    report = core.audit(open("symbols/components/Card.js").read(), "components/Card.js")
    print([w["message"] for w in report["warnings"]][:5])

The platform functions are async (`asyncio.run(core.list_projects())`).
"""

from ._version import PACKAGE_VERSION
from .api import (
    SymbolsAPIError,
    create_project,
    get_project,
    list_projects,
    publish,
    push,
    save_changes,
)
from .convert import to_platform_json
from .docs import list_docs, read_doc, search_docs, skills_dir
from .frank import (
    apply_edit_ops,
    audit,
    audit_project,
    explain_rule,
    log as frankability_log,
    prescribe,
    rollback,
    safe_fix,
    snapshots,
    verify,
)
from .project import cached_token, project_context

__all__ = [
    "PACKAGE_VERSION",
    "SymbolsAPIError",
    "apply_edit_ops",
    "audit",
    "audit_project",
    "cached_token",
    "create_project",
    "explain_rule",
    "frankability_log",
    "get_project",
    "list_docs",
    "list_projects",
    "prescribe",
    "project_context",
    "publish",
    "push",
    "read_doc",
    "rollback",
    "safe_fix",
    "save_changes",
    "search_docs",
    "skills_dir",
    "snapshots",
    "to_platform_json",
    "verify",
]
