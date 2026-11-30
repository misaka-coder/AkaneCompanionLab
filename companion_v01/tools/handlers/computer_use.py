"""The existing Satellite adapter with desktop-specific argument validation."""
from .adapters import DesktopSatelliteToolHandler


class ComputerUseToolHandler(DesktopSatelliteToolHandler):
    required_skills = ("pc-use",)

    def __init__(self, *, offer_source=None):
        super().__init__(tool_id="computer_use", offer_source=offer_source)

    def contract_reference(self, digest):
        """Shorter encoding of the entire digest; no aliases or weaker identity."""
        import base64
        return "cu_" + base64.urlsafe_b64encode(bytes.fromhex(digest)).decode("ascii").rstrip("=")
