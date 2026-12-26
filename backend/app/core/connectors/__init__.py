"""App connectors through Composio. See catalog.py for the apps and actions,
service.py for connecting and disconnecting, and runtime.py for what the call
engine and AI brain call during and after a call.

The seam the AI brain uses (agreed 26 Dec 2026, docs/contracts/AGENT_API.md):
  connector_tool_schemas(session, tenant_id, agent_id, language, enabled_slugs=None)
  is_connector_tool(name)
  run_connector_tool(session, tenant_id, agent_id, call_id, name, arguments, language, call_context=None)
  run_after_call_actions(session, tenant_id, agent_id, call_id, outcome)
"""
from app.core.connectors.runtime import (  # noqa: F401
    connector_tool_schemas,
    is_connector_tool,
    run_after_call_actions,
    run_connector_tool,
)
