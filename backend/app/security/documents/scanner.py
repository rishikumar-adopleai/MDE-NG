import re
import socket
import struct
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from threading import BoundedSemaphore

from app.core.config import settings
from app.security.documents.budget import remaining_seconds
from app.security.documents.binary import inspect_binary
from app.security.documents.policy import DOCUMENT_EXTENSIONS, reject, validate_document

_scan_slots = BoundedSemaphore(2)


class ScanStatus(StrEnum):
    CLEAN = "clean"
    SYNTHETIC = "synthetic"
    DETECTED = "detected"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    UNSUPPORTED = "unsupported"
    STALE = "stale_signatures"


@dataclass(frozen=True)
class ScanResult:
    status: ScanStatus
    engine: str = ""
    signatures: str = ""


def _reply(client: socket.socket, deadline: float) -> bytes:
    data = bytearray()
    while len(data) <= 1024:
        client.settimeout(max(0.001, deadline - time.monotonic()))
        if time.monotonic() >= deadline:
            raise TimeoutError
        block = client.recv(256)
        if not block:
            break
        data.extend(block)
        if data.endswith(b"\0") and data.count(0) == 1:
            return bytes(data[:-1])
    raise ValueError("Invalid scanner reply")


def _clamd(content: bytes, now: datetime) -> ScanResult:
    if not settings.document_clamd_socket or not hasattr(socket, "AF_UNIX"):
        return ScanResult(ScanStatus.UNAVAILABLE)
    timeout = remaining_seconds(settings.document_scan_timeout_seconds)
    deadline = time.monotonic() + timeout
    path = str(settings.document_clamd_socket)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(path)
            client.sendall(b"zVERSION\0")
            version = _reply(client, deadline).decode("ascii")
        match = re.fullmatch(r"ClamAV ([0-9.]+)/([0-9]+)/(.+)", version)
        if not match:
            return ScanResult(ScanStatus.STALE)
        engine, signatures, date = match.groups()
        try:
            updated = datetime.strptime(date, "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
        except ValueError:
            return ScanResult(ScanStatus.STALE)
        if not timedelta(hours=-1) <= now - updated <= timedelta(
            hours=settings.document_max_signature_age_hours
        ):
            return ScanResult(ScanStatus.STALE)

        def send(client, data):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            client.settimeout(remaining)
            client.sendall(data)

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(max(0.001, deadline - time.monotonic()))
            client.connect(path)
            send(client, b"zINSTREAM\0")
            for offset in range(0, len(content), 65536):
                block = content[offset:offset + 65536]
                send(client, struct.pack("!I", len(block)) + block)
            send(client, b"\0\0\0\0")
            result = _reply(client, deadline)
        if result == b"stream: OK":
            return ScanResult(ScanStatus.CLEAN, engine, signatures)
        if result.startswith(b"stream: ") and result.endswith(b" FOUND"):
            return ScanResult(ScanStatus.DETECTED)
        if b"size limit" in result.lower() or b"unsupported" in result.lower():
            return ScanResult(ScanStatus.UNSUPPORTED)
        return ScanResult(ScanStatus.FAILED)
    except TimeoutError:
        return ScanResult(ScanStatus.TIMEOUT)
    except OSError:
        return ScanResult(ScanStatus.UNAVAILABLE)
    except ValueError:
        return ScanResult(ScanStatus.FAILED)


def scan(content: bytes, *, synthetic: bool) -> ScanResult:
    if settings.document_scanner == "synthetic" and settings.app_env == "dev" and synthetic:
        return ScanResult(ScanStatus.SYNTHETIC)
    if settings.document_scanner != "clamd" or not _scan_slots.acquire(timeout=remaining_seconds(1)):
        return ScanResult(ScanStatus.UNAVAILABLE)
    try:
        return _clamd(content, datetime.now(UTC))
    finally:
        _scan_slots.release()


def inspect_document(
    filename: str, content: bytes, declared: str | None = None,
    *, synthetic: bool, allowed: frozenset[str] = DOCUMENT_EXTENSIONS, intake: bool = False,
) -> tuple[str, ScanResult]:
    extension = validate_document(filename, content, declared, allowed=allowed, intake=intake)
    result = scan(content, synthetic=synthetic)
    if result.status == ScanStatus.DETECTED:
        reject("document_malware", "The document did not pass security inspection.")
    if result.status not in {ScanStatus.CLEAN, ScanStatus.SYNTHETIC}:
        reject("document_scan_" + result.status, "Document security inspection is unavailable.", 503)
    if extension not in {".txt", ".md", ".json", ".xml", ".zip"}:
        inspect_binary(extension, content, display_name=filename, intake=intake)
    return extension, result
