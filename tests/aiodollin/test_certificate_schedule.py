"""Pre-expiry planning uses the certificate's UTC validity, including short lifetimes."""

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.holabrain.aiodollin.certificate_schedule import (
    CertificateValidity,
    retry_delay,
)
from tests.certificate_material import material

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("lifetime", [timedelta(days=100), timedelta(hours=2)])
def test_renew_before_expiry_with_a_bounded_margin(lifetime):
    end = NOW + lifetime
    pem, _ = material(NOW, end)
    validity = CertificateValidity.from_pem(pem)
    assert validity.expires_at == end
    due = validity.renew_at(NOW)
    assert NOW + lifetime / 2 <= due < end
    assert end - due <= timedelta(days=1)


def test_elapsed_or_very_short_validity_waits_before_retrying():
    for lifetime in (timedelta(days=1), timedelta(seconds=3)):
        pem, _ = material(NOW, NOW + lifetime)
        validity = CertificateValidity.from_pem(pem)
        now = NOW if lifetime.seconds else NOW + timedelta(days=5)
        assert validity.renew_at(now) >= now + timedelta(minutes=1)


def test_clock_shifts_keep_the_original_deadline_or_use_a_retry_floor():
    pem, _ = material(NOW, NOW + timedelta(days=10))
    validity = CertificateValidity.from_pem(pem)
    assert validity.renew_at(NOW) == validity.renew_at(NOW - timedelta(hours=2))
    late = NOW + timedelta(days=11)
    assert late < validity.renew_at(late) <= late + timedelta(hours=1)


def test_invalid_pem_and_repeated_failures_have_bounded_retries():
    assert CertificateValidity.from_pem("invalid") is None
    delays = [retry_delay(n) for n in (1, 2, 20, 20000)]
    assert timedelta(minutes=1) <= delays[0] <= delays[1] <= delays[2]
    assert delays[2] == delays[3] <= timedelta(hours=1)
