"""TLS certificate expiry check."""

import math
import socket
import ssl
from datetime import datetime, timezone
from typing import Optional, Tuple

from .config import SSLTarget
from .models import CRITICAL, OK, WARNING, CheckResult

_SEQUENCE = 0x30
_VERSION_TAG = 0xA0
_UTC_TIME = 0x17
_GENERALIZED_TIME = 0x18


def fetch_certificate(target: SSLTarget, verify: bool) -> bytes:
    """Complete a TLS handshake and return the leaf certificate as DER."""
    context = ssl.create_default_context()
    if not verify:
        # Only used to read an expiry date; no application data is ever sent.
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    address = (target.address or target.host, target.port)
    with socket.create_connection(address, timeout=target.timeout_seconds) as raw:
        with context.wrap_socket(raw, server_hostname=target.host) as tls:
            der = tls.getpeercert(binary_form=True)
    if not der:
        raise ssl.SSLError("server sent no certificate")
    return der


def _read_tlv(data: bytes, offset: int) -> Tuple[int, int, int]:
    """Return (tag, content start, content end) of the DER element at offset."""
    tag, length = data[offset], data[offset + 1]
    start = offset + 2
    if length & 0x80:
        size = length & 0x7F
        length = int.from_bytes(data[start : start + size], "big")
        start += size
    if start + length > len(data):
        raise ValueError("truncated certificate")
    return tag, start, start + length


def certificate_expiry(der: bytes) -> datetime:
    """Extract notAfter from a DER certificate.

    The ssl module only decodes certificates that passed verification, but the
    expiry date matters most for the ones that did not. RFC 5280 layout:
    Certificate { tbs { [version], serial, sigAlg, issuer, validity { .. } } }
    """
    try:
        _, offset, _ = _read_tlv(der, 0)
        _, offset, _ = _read_tlv(der, offset)
        tag, _, end = _read_tlv(der, offset)
        if tag == _VERSION_TAG:
            offset = end
        for _ in range(3):  # serial, signature algorithm, issuer
            _, _, offset = _read_tlv(der, offset)
        tag, offset, _ = _read_tlv(der, offset)
        if tag != _SEQUENCE:
            raise ValueError("validity field not found")
        _, _, offset = _read_tlv(der, offset)  # notBefore
        tag, start, end = _read_tlv(der, offset)
        text = der[start:end].decode("ascii")
        if tag == _UTC_TIME:
            # RFC 5280: two-digit years 50-99 are 19xx, 00-49 are 20xx.
            text = ("19" if int(text[:2]) >= 50 else "20") + text
        elif tag != _GENERALIZED_TIME:
            raise ValueError("unexpected time type")
        return datetime.strptime(text, "%Y%m%d%H%M%SZ").replace(tzinfo=timezone.utc)
    except (IndexError, ValueError) as exc:
        raise ValueError("cannot parse certificate: {}".format(exc)) from exc


def check_ssl(target: SSLTarget, now: Optional[datetime] = None) -> CheckResult:
    details = {
        "host": target.host,
        "port": target.port,
        "address": target.address,
        "expires_at": None,
        "days_remaining": None,
        "verified": False,
    }

    def result(status: str, message: str) -> CheckResult:
        return CheckResult("ssl", target.label, status, message, details)

    verify_error = None
    try:
        try:
            der = fetch_certificate(target, verify=target.verify)
            details["verified"] = target.verify
        except ssl.SSLCertVerificationError as exc:
            verify_error = getattr(exc, "verify_message", "") or str(exc)
            der = fetch_certificate(target, verify=False)
        expires = certificate_expiry(der)
    except (OSError, ValueError) as exc:
        if verify_error:
            return result(CRITICAL, "certificate verification failed: {}".format(verify_error))
        reason = "timed out" if isinstance(exc, socket.timeout) else str(exc)
        return result(CRITICAL, "TLS check failed: {}".format(reason or type(exc).__name__))

    now = now or datetime.now(timezone.utc)
    remaining = (expires - now).total_seconds() / 86400
    details["expires_at"] = expires.strftime("%Y-%m-%dT%H:%M:%SZ")
    details["days_remaining"] = math.floor(remaining)
    date = expires.strftime("%Y-%m-%d")

    if remaining <= 0:
        return result(CRITICAL, "certificate expired on {}".format(date))
    if verify_error:
        return result(CRITICAL, "certificate verification failed: {}".format(verify_error))
    message = "expires in {} days ({})".format(math.floor(remaining), date)
    if remaining < target.critical_days:
        return result(CRITICAL, message)
    if remaining < target.warning_days:
        return result(WARNING, message)
    return result(OK, message)
