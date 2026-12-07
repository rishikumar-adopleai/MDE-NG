"""Field classification and disclosure helpers for authorized application views."""

from collections.abc import Mapping
from enum import StrEnum
from functools import lru_cache
from re import compile as pattern
from unicodedata import normalize

from starlette.responses import JSONResponse


class DataClass(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


def field_key(name: str) -> str:
    return "".join(
        character for character in normalize("NFKC", name).casefold() if character.isalnum()
    )


RESTRICTED = frozenset(
    """
    ssn fullssn last4ssn ssnlast4 socialsecuritynumber socialsecuritynumberlast4 taxid tin
    dob dobraw dobvalue dateofbirth birthdate birthyear birthdatetime driverslicensenumber
    passportnumber edipi dodid nationalid governmentidentifier medicareid insuranceid
    password newpassword currentpassword passwordhash passwordsalt authorization apikey
    accesskey secret clientsecret token accesstoken refreshtoken sessiontoken csrfsecret
    csrfkey signingkey databaseurl databaseconnectionstring privatekey bearer cookie
    setcookie rawprompt rawresponse providerresponse base64 rawbytes quarantineStorage
""".casefold().split()
)
CONTACT = frozenset(
    """
    phone phonenumber mobile mobilenumber telephone telephoneNumber email emailaddress
    contactphone claimantphone veteranphone contactemail claimantemail veteranemail
    phoneNumberForContact emailAddressForContact fax
""".casefold().split()
)
ADDRESS = frozenset(
    """
    streetaddress streetaddress1 streetaddress2 addressline1 addressline2 mailingaddress
    residentialaddress homeaddress street street1 street2 address address1 address2
""".split()
)
INTERNAL = frozenset({"revision", "version", "status", "stage", "priority", "workflowstatus"})
PUBLIC = frozenset({"publicguidance", "publicfacilityname"})

_SSN = pattern(r"(?<!\d)\d{3}[\s\-‐‑–—]+\d{2}[\s\-‐‑–—]+\d{4}(?!\d)")
_LABELED_SSN = pattern(r"(?i)\b(SSN|social security(?: number)?)\s*[:=#]?\s*\d{9}(?!\d)")
_EMAIL = pattern(r"(?i)[\w.!#$%&'*+/=?^\x60{|}~-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = pattern(
    r"(?<![\w-])(?:\+?1[ .-]?)?(?:\(\d{3}\)[ .-]?|\d{3}[ .-])\d{3}[ .-]?\d{4}(?![\w-])"
)
_DOB = pattern(
    r"(?i)\b(DOB|date[ _-]of[ _-]birth|birth[ _-]date)\s*[:=]?\s*"
    r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\b"
)
_SECRET = pattern(
    r"(?i)\b(password|authorization|api[ _-]?key|secret|session[ _-]?token|"
    r"access[ _-]?token|refresh[ _-]?token)\s*[:=]\s*(?:bearer\s+)?[^\s,;]+"
)
_DSN = pattern(r"(?i)\b(?:postgres(?:ql)?(?:\+\w+)?|mysql(?:\+\w+)?)://[^\s]+")
_CONTROL = pattern(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FORMATTED = pattern(r"[０-９＠．－＋（）]")
_JWT = pattern(r"\beyJ[0-9A-Za-z_-]+\.eyJ[0-9A-Za-z_-]+\.[0-9A-Za-z_-]+\b")


def classify_field(name: str) -> DataClass:
    key = field_key(name)
    if key in RESTRICTED:
        return DataClass.RESTRICTED
    if key in INTERNAL:
        return DataClass.INTERNAL
    if key in PUBLIC:
        return DataClass.PUBLIC
    return DataClass.CONFIDENTIAL


def redact_text(value: str, *, contacts: bool = True) -> str:
    if not value.isascii():
        value = _FORMATTED.sub(lambda match: normalize("NFKC", match.group()), value)
    if not value.isprintable():
        value = _CONTROL.sub("", value)
    value = _SSN.sub("[SSN redacted]", value)
    # Only skip scans when a required part of the existing pattern is absent.
    # Keep Unicode case-insensitive label matching in the original regexes.
    lowered = value.lower() if value.isascii() else None
    if lowered is None or "ssn" in lowered or "social security" in lowered:
        value = _LABELED_SSN.sub(r"\1 [redacted]", value)
    if ("/" in value or "-" in value) and (
        lowered is None or "dob" in lowered or "birth" in lowered
    ):
        value = _DOB.sub(r"\1 [redacted]", value)
    if ":" in value or "=" in value:
        value = _SECRET.sub(r"\1 [redacted]", value)
    if "://" in value:
        value = _DSN.sub("[connection string redacted]", value)
    if "eyJ" in value:
        value = _JWT.sub("[token redacted]", value)
    if contacts:
        if "@" in value:
            value = _EMAIL.sub("[email redacted]", value)
        value = _PHONE.sub("[phone redacted]", value)
    return value


def project_fields(value, *, contacts: bool = False):
    """Apply restricted-field omission recursively, without editing source records."""
    if isinstance(value, Mapping):
        projected = {}
        for key, item in value.items():
            name = field_key(key)
            if name in RESTRICTED or name in ADDRESS or (name in CONTACT and not contacts):
                continue
            safe_key = redact_text(key, contacts=True)
            if safe_key != key:
                # Dynamic keys may themselves be identifiers. Avoid collisions with another key.
                continue
            projected[key] = project_fields(item, contacts=contacts and name in CONTACT)
        return projected
    if isinstance(value, list):
        return [project_fields(item, contacts=contacts) for item in value]
    if isinstance(value, str):
        return redact_text(value, contacts=not contacts)
    return value


class PrivateJSONResponse(JSONResponse):
    """A last-line restricted-field safeguard for workspace API responses."""

    def render(self, content) -> bytes:
        return super().render(_response_values(content))


def _response_values(value):
    omitted = RESTRICTED | ADDRESS

    @lru_cache(maxsize=1024)
    def include_key(key: str) -> bool:
        return field_key(key) not in omitted

    @lru_cache(maxsize=4096)
    def redact_repeated_text(text: str) -> str:
        return redact_text(text, contacts=False)

    def visit(item):
        if isinstance(item, dict):
            return {key: visit(child) for key, child in item.items() if include_key(key)}
        if isinstance(item, list):
            return [visit(child) for child in item]
        if isinstance(item, str):
            return redact_repeated_text(item)
        return item

    return visit(value)
