"""Plan bounded MQTT renewal attempts from a certificate's UTC validity interval."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from cryptography import x509

MIN_DELAY = timedelta(minutes=1)
MAX_MARGIN = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class CertificateValidity:
    starts_at: datetime
    expires_at: datetime

    @classmethod
    def from_pem(cls, pem: str) -> CertificateValidity | None:
        try:
            cert = x509.load_pem_x509_certificate(pem.encode())
            return cls(cert.not_valid_before_utc, cert.not_valid_after_utc)
        except ValueError:
            return None

    def renew_at(self, now: datetime) -> datetime:
        margin = min(MAX_MARGIN, (self.expires_at - self.starts_at) / 5)
        return max(now + MIN_DELAY, self.expires_at - margin)


def retry_delay(failures: int) -> timedelta:
    """Back off from one minute to one hour, including for unreadable certificates."""
    return min(timedelta(hours=1), MIN_DELAY * 2 ** min(6, max(0, failures - 1)))
