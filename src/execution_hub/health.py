from dataclasses import dataclass
from datetime import datetime, timezone

from execution_hub.formatting import format_timestamp


@dataclass
class ClientHealth:
    configured: bool = True
    authenticated: bool = False
    last_success: datetime | None = None
    last_error: str | None = None

    def record_success(self) -> None:
        self.authenticated = True
        self.last_success = datetime.now(timezone.utc)
        self.last_error = None

    def record_error(self, message: str) -> None:
        self.last_error = message

    def to_dict(self) -> dict:
        return {
            "configured": self.configured,
            "authenticated": self.authenticated,
            "last_success": format_timestamp(self.last_success) if self.last_success else None,
            "last_error": self.last_error,
        }
