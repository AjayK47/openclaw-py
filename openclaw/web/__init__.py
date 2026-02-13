"""
Web: Control UI + WebChat dashboard
=====================================

Serves a lightweight web dashboard from FastAPI:
  - Overview/Dashboard (gateway status, uptime, connections)
  - WebChat (browser-based chat via gateway WS)
  - Sessions (list/manage)
  - Channels (status display)
  - Config (JSON editor)

Reference:
    reference-repo/ui/ (Lit-based SPA)
    reference-repo/src/gateway/control-ui.ts
"""

from openclaw.web.control_ui import mount_control_ui

__all__ = ["mount_control_ui"]
