"""
Gateway package — WebSocket/HTTP server core.
==============================================

The Gateway is the central hub of OpenClaw. It provides:
- WebSocket server for real-time communication with clients
- HTTP REST endpoints for health checks and status
- Authentication for both WS and HTTP connections
- Event broadcasting to all connected clients
"""

# Lazy imports to avoid circular dependency issues
# Import GatewayServer explicitly where needed:
#   from openclaw.gateway.server import GatewayServer
