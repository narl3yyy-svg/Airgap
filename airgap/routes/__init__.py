"""HTTP route registration."""

from airgap.routes.api import register_api_routes
from airgap.routes.share import register_share_routes
from airgap.routes.ws import register_ws_routes

__all__ = ["register_api_routes", "register_share_routes", "register_ws_routes"]