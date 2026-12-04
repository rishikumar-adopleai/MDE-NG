import base64
import binascii
import io
import json
import re
import stat
import struct
import unicodedata
import zipfile
import zlib
from pathlib import PurePosixPath
from xml.etree import ElementTree
from xml.parsers import expat

MAX_FILE_BYTES = 5 * 1024**2
MAX_XML_BYTES = 2 * 1024**2
MAX_BATCH_BYTES = 24 * 1024**2
MAX_ARCHIVE_BYTES = 24 * 1024**2
MAX_MEMBERS = 64
MAX_PAGES = 40
MAX_IMAGE_PIXELS = 12_000_000
INTAKE_FILE_BYTES = 10 * 1024**2
INTAKE_XML_BYTES = 7 * 1024**2
INTAKE_BATCH_BYTES = 50 * 1024**2
INTAKE_MAX_PAGES = 100
INTAKE_REFERENCE_BYTES = 4 * 1024**2
INTAKE_REFERENCE_EXTENSIONS = frozenset({".md", ".json"})
POLICY_VERSION = "layer4-1"
MEDIA_TYPES = {
    ".pdf": {"application/pdf"},
    ".xml": {"application/xml", "text/xml"},
    ".md": {"text/markdown", "text/x-markdown", "text/plain"},
    ".json": {"application/json", "text/json", "text/plain"},
    ".txt": {"text/plain"},
    ".png": {"image/png"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".bmp": {"image/bmp", "image/x-ms-bmp"},
    ".tif": {"image/tiff"},
    ".tiff": {"image/tiff"},
    ".webp": {"image/webp"},
    ".zip": {"application/zip", "application/x-zip-compressed"},
}
DOCUMENT_EXTENSIONS = frozenset(MEDIA_TYPES) - {".zip"}
CLINICAL_EXTENSIONS = frozenset({".pdf", ".txt"})
_RESERVED = re.compile(r"(?i)^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])$")


def intake_file_limit(extension: str) -> int:
    if extension in INTAKE_REFERENCE_EXTENSIONS:
        return INTAKE_REFERENCE_BYTES
    return {".xml": INTAKE_XML_BYTES, ".zip": INTAKE_BATCH_BYTES}.get(extension, INTAKE_FILE_BYTES)


def reject(reason: str, message: str, status: int = 422) -> None:
    # The isolated binary parser imports the numeric limits without loading the web stack.
    from app.security.errors import SecurityRejection

    raise SecurityRejection(status, reason, message)


def safe_filename(raw: str) -> str:
    name = unicodedata.normalize("NFC", raw)
    normalized = unicodedata.normalize("NFKC", name)
    if (
        not name or name in {".", ".."} or name.startswith(".")
        or name != name.strip() or name.endswith(".")
        or any(ch in '/\\:<>|?*"\u2044\u2215' for ch in normalized)
        or any(unicodedata.category(ch).startswith("C") for ch in name)
        or len(name.encode("utf-8")) > 150
        or _RESERVED.fullmatch(normalized.split(".")[0].rstrip())
    ):
        reject("document_filename", "The file name is unsafe or too long.")
    return name


def canonical_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name).casefold()


def parse_xml(contents: bytes, *, intake: bool = False) -> ElementTree.Element:
    limit = INTAKE_XML_BYTES if intake else MAX_XML_BYTES
    if len(contents) > limit:
        reject("document_xml_size", f"An XML document may be up to {limit // 1024**2} MiB.", 413)
    try:
        text = contents.decode("utf-8-sig")
    except UnicodeError:
        reject("document_xml", "The XML file must use UTF-8.")
    parser = expat.ParserCreate(encoding="UTF-8", namespace_separator=" ")
    stack: list[int] = []
    elements = 0

    def unsafe(*_args):
        reject("document_xml_resource", "XML declarations referencing resources are unsupported.")

    def start(name, attrs):
        nonlocal elements
        elements += 1
        if len(stack) >= 40 or elements > 12_000 or len(attrs) > 48:
            reject("document_xml_complexity", "The XML exceeds the structural limits.")
        if name.startswith("http://www.w3.org/2001/XInclude ") or any(
            key in {
                "http://www.w3.org/2001/XMLSchema-instance schemaLocation",
                "http://www.w3.org/2001/XMLSchema-instance noNamespaceSchemaLocation",
                "http://www.w3.org/XML/1998/namespace base",
            }
            for key in attrs
        ):
            unsafe()
        if len(name) > 512 or any(len(key) > 512 or len(value) > 4096 for key, value in attrs.items()):
            reject("document_xml_complexity", "An XML element or attribute exceeds the size limit.")
        stack.append(0)

    def characters(value):
        if stack:
            stack[-1] += len(value)
            if stack[-1] > 16_384:
                reject("document_xml_complexity", "An XML text field exceeds the size limit.")

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _name: stack.pop()
    parser.CharacterDataHandler = characters
    parser.StartDoctypeDeclHandler = unsafe
    parser.EntityDeclHandler = unsafe
    parser.ExternalEntityRefHandler = unsafe
    parser.ProcessingInstructionHandler = unsafe
    try:
        parser.Parse(text, True)
        return ElementTree.fromstring(text)
    except (expat.ExpatError, ElementTree.ParseError):
        reject("document_xml", "The XML file is malformed.")


def decode_upload_base64(value: object) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * ((MAX_FILE_BYTES + 2) // 3):
        reject("document_base64_size", "The encoded document is invalid or too large.", 413)
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        reject("document_base64", "The encoded document could not be read.")
    if not data or len(data) > MAX_FILE_BYTES:
        reject("document_base64_size", "The encoded document is empty or too large.", 413)
    return data


def validate_document(
    filename: str, content: bytes, declared: str | None = None,
    *, allowed: frozenset[str] = DOCUMENT_EXTENSIONS, intake: bool = False,
) -> str:
    extension = PurePosixPath(safe_filename(filename)).suffix.lower()
    if extension not in allowed or (extension in INTAKE_REFERENCE_EXTENSIONS and not intake):
        reject("document_type", "This file type is unsupported for the selected operation.")
    cap = {".xml": MAX_XML_BYTES, ".zip": MAX_ARCHIVE_BYTES}.get(extension, MAX_FILE_BYTES)
    if intake:
        cap = intake_file_limit(extension)
    if len(content) > cap:
        reject("document_size", "The source file exceeds the size limit.", 413)
    if not content:
        reject("document_empty", "The source file must be nonempty.")
    mime = (declared or "").split(";", 1)[0].strip().lower()
    if mime and mime not in MEDIA_TYPES[extension] | {"application/octet-stream"}:
        reject("document_mime", "The declared file type does not match the selected format.")
    if extension == ".xml":
        parse_xml(content, intake=intake)
    elif extension in {".txt", ".md", ".json"}:
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeError:
            reject("document_signature", "The text file must use UTF-8.")
        if not decoded.strip() or decoded.count("\f") >= (INTAKE_MAX_PAGES if intake else MAX_PAGES) or any(
            ord(ch) < 32 and ch not in "\r\n\t\f" for ch in decoded
        ) or decoded.lstrip().startswith(("<", "#!")) or content.startswith(b"%PDF-"):
            reject("document_signature", "The file is not supported plain text.")
        if extension == ".json":
            def invalid_constant(value: str):
                raise ValueError(value)

            try:
                json.loads(decoded, parse_constant=invalid_constant, parse_int=str, parse_float=str)
            except (ValueError, RecursionError):
                reject("document_signature", "The JSON file is malformed or nested too deeply.")
    elif extension == ".webp":
        if not (content.startswith(b"RIFF") and len(content) >= 12 and content[8:12] == b"WEBP"):
            reject("document_signature", "The file data does not match its format.")
    else:
        magic = {
            ".pdf": (b"%PDF-",), ".zip": (b"PK\x03\x04",),
            ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",),
            ".jpeg": (b"\xff\xd8\xff",), ".bmp": (b"BM",),
            ".tif": (b"II*\x00", b"MM\x00*"), ".tiff": (b"II*\x00", b"MM\x00*"),
        }[extension]
        if not content.startswith(magic):
            reject("document_signature", "The file data does not match its format.")
        if extension in {".tif", ".tiff"}:
            _check_tiff_frames(content, INTAKE_MAX_PAGES if intake else MAX_PAGES)
    return extension


def _check_tiff_frames(content: bytes, page_limit: int = MAX_PAGES) -> None:
    # Validate TIFF IFD chain without hanging on cyclic offsets; allow up to MAX_PAGES frames.
    order = "little" if content.startswith(b"II") else "big"
    offset = int.from_bytes(content[4:8], order)
    seen_offsets: set[int] = set()
    frames = 0
    while offset:
        if offset in seen_offsets or offset < 8 or offset + 2 > len(content):
            reject("document_binary_unsafe", "The TIFF image directory is invalid.")
        seen_offsets.add(offset)
        count = int.from_bytes(content[offset:offset + 2], order)
        first = offset + 2
        end = first + 12 * count
        if not count or end + 4 > len(content):
            reject("document_binary_unsafe", "The TIFF image directory is invalid.")
        frames += 1
        if frames > page_limit:
            reject("document_image_frames", f"TIFF images may contain at most {page_limit} frames.")
        offset = int.from_bytes(content[end:end + 4], order)


def archive_documents(content: bytes, *, intake: bool = False) -> list[tuple[str, bytes]]:
    if len(content) > (INTAKE_BATCH_BYTES if intake else MAX_ARCHIVE_BYTES):
        reject("archive_size", "The ZIP exceeds the upload size limit.", 413)
    entries, identities = [], {}
    spans = []
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            if not members or len(members) > MAX_MEMBERS:
                reject("archive_entries", "The ZIP exceeds the allowed number of entries.", 413)
            for member in members:
                is_directory = member.is_dir()
                raw = member.orig_filename
                parts = raw.removesuffix("/").split("/")
                if len(raw) > 450 or len(parts) > 12 or any(part in {"", ".", ".."} for part in parts):
                    reject("archive_path", "The ZIP contains an unsafe path.")
                names = [safe_filename(part) for part in parts]
                path = tuple(canonical_name(part) for part in names)
                mode = stat.S_IFMT(member.external_attr >> 16)
                if (
                    member.flag_bits & (1 | 32 | 64)
                    or member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                    or mode not in {0, stat.S_IFDIR if is_directory else stat.S_IFREG}
                ):
                    reject("archive_member", "The ZIP contains an unsupported or encrypted entry.")
                if path in identities or any(
                    identities.get(path[:i]) is False for i in range(1, len(path))
                ) or (not is_directory and any(p[:len(path)] == path for p in identities)):
                    reject("archive_collision", "The ZIP contains conflicting paths.")
                identities[path] = is_directory
                offset = member.header_offset
                if offset < 0 or offset + 30 > archive.start_dir:
                    reject("archive_structure", "The ZIP contains conflicting entry headers.")
                signature, _, flags, method, _, _, crc, compressed, size, namesize, extra = (
                    struct.unpack_from("<4s5H3I2H", content, offset)
                )
                start = offset + 30 + namesize + extra
                end = start + member.compress_size
                if (
                    signature != b"PK\x03\x04" or flags != member.flag_bits or method != member.compress_type
                    or end > archive.start_dir or any(offset < right and end > left for left, right in spans)
                    or (not flags & 8 and (crc, compressed, size) != (
                        member.CRC, member.compress_size, member.file_size
                    ))
                ):
                    reject("archive_structure", "The ZIP contains conflicting entry headers.")
                descriptor_end = end
                if flags & 8:
                    descriptor_start = end + (4 if content[end:end+4] == b"PK\x07\x08" else 0)
                    descriptor_end = descriptor_start + 12
                    if descriptor_end > archive.start_dir or struct.unpack_from(
                        "<3I", content, descriptor_start
                    ) != (member.CRC, member.compress_size, member.file_size):
                        reject("archive_structure", "The ZIP contains conflicting entry headers.")
                if any(offset < right and descriptor_end > left for left, right in spans):
                    reject("archive_structure", "The ZIP contains overlapping entries.")
                spans.append((offset, descriptor_end))
                # zipfile checks the recorded member name against the local header.
                with archive.open(member):
                    pass
                if is_directory:
                    if member.file_size:
                        reject("archive_member", "A ZIP directory contains unexpected data.")
                member_cap = intake_file_limit(PurePosixPath(names[-1]).suffix.lower()) if intake and not is_directory else (INTAKE_FILE_BYTES if intake else MAX_FILE_BYTES)
                cap = min(member_cap, (INTAKE_BATCH_BYTES if intake else MAX_BATCH_BYTES) - total, 100 * max(1, member.compress_size))
                if member.file_size > cap:
                    reject("archive_expansion", "The ZIP exceeds the expanded size or compression limit.", 413)
                encoded = memoryview(content)[start:end]
                if method == zipfile.ZIP_DEFLATED:
                    decoder = zlib.decompressobj(-15)
                    blocks = bytearray()
                    for index in range(0, len(encoded), 65536):
                        blocks.extend(decoder.decompress(encoded[index:index+65536], cap + 1 - len(blocks)))
                        if len(blocks) > cap:
                            reject("archive_expansion", "The ZIP exceeds the expanded size limit.", 413)
                    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                        reject("archive_structure", "The ZIP contains conflicting compressed data.")
                    expanded = bytes(blocks)
                else:
                    if len(encoded) > cap:
                        reject("archive_expansion", "The ZIP exceeds the expanded size limit.", 413)
                    expanded = bytes(encoded)
                if len(expanded) != member.file_size or zlib.crc32(expanded) != member.CRC:
                    reject("archive_structure", "The ZIP contains conflicting entry metadata.")
                if is_directory:
                    continue
                validate_document(names[-1], expanded, intake=intake)
                total += len(expanded)
                entries.append((names[-1], expanded))
    except (OSError, ValueError, EOFError, RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error):
        reject("archive_structure", "The ZIP could not be read safely.")
    if not entries:
        reject("archive_empty", "The ZIP must contain supported documents.")
    return entries
