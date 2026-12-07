"""Bounded subprocess entry point for untrusted binary document parsers."""

import json
import os
import re
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from threading import BoundedSemaphore
from typing import Never

from app.security.documents.budget import compute_ocr_timeout_seconds, remaining_seconds
from app.security.documents.policy import INTAKE_FILE_BYTES, INTAKE_MAX_PAGES, MAX_FILE_BYTES, MAX_IMAGE_PIXELS, MAX_PAGES, reject

_parser_slots = BoundedSemaphore(2)
_backend_root = Path(__file__).resolve().parents[3]
_pdf_object_limit = 5_000
_static_pdf_object_limit = 20_000
_pdf_definition_limit = 256 * 1024
_static_script_definition_limit = 2 * 1024**2
_static_form_names = frozenset({"AA", "OpenAction", "JavaScript", "JS", "URI"})
_unsafe_pdf_names = frozenset(
    "AA OpenAction JavaScript JS Launch EmbeddedFile EmbeddedFiles Filespec RichMedia "
    "SubmitForm ImportData GoToR GoToE URI Rendition Movie Sound 3D XFA "
    "Collection FileAttachment Screen RemoteGoTo".split()
)
_pdf_tokens = re.compile(r"%[^\r\n]*|<<|<[\da-fA-F\s]*>|\(|/[^\s/<>{}\[\]()%]+")
_binary_rejections = {
    "document_pdf_locked": "The PDF is encrypted. Select an unlocked copy.",
    "document_pdf_pages": f"The PDF must contain between 1 and {MAX_PAGES} pages.",
    "document_pdf_embedded": "The PDF contains embedded files.",
    "document_pdf_active_content": "The PDF contains blocked actions or external links.",
    "document_pdf_complexity": "The PDF exceeds the document structure limits.",
    "document_pdf_damaged": "The PDF structure is damaged. Select a readable copy.",
    "document_image_dimensions": "A page or image exceeds the allowed dimensions.",
    "document_image_pages": "Only single-page images are supported.",
    "document_binary_unsafe": "The document could not be read within the parser limits.",
}


class BinaryPolicyError(ValueError):
    """Carry a fixed rejection code across the parser subprocess."""


def check_pixels(width: int, height: int) -> None:
    if not 0 < width <= 12_000 or not 0 < height <= 12_000 or width * height > MAX_IMAGE_PIXELS:
        raise BinaryPolicyError("document_image_dimensions")


def inspect_binary(
    extension: str, content: bytes, *, action: str = "inspect", display_name: str | None = None, intake: bool = False,
) -> dict:
    from app.core.config import settings

    def failure(reason: str, message: str) -> Never:
        reject(reason, f"{display_name}: {message}" if display_name else message)

    if os.name != "posix":
        reject("document_parser_unavailable", "Isolated document inspection is unavailable.", 503)
    if not _parser_slots.acquire(timeout=remaining_seconds(1)):
        reject("document_parser_busy", "Document inspection is busy. Try again shortly.", 503)
    try:
        static_forms = settings.app_env == "dev" and settings.document_scanner == "synthetic"
        command = [sys.executable, "-m", "app.security.documents.binary", extension, action]
        if intake or action == "extract-intake":
            command.append("intake-limits")
        if static_forms and extension == ".pdf":
            command.append("static-form")
        parser_timeout = (
            compute_ocr_timeout_seconds(MAX_PAGES)
            if action in {"extract", "extract-intake", "extract-fixture"}
            else (30.0 if intake else 15.0)
        )
        sub_timeout = remaining_seconds(parser_timeout)
        proc = subprocess.Popen(
            command,
            cwd=_backend_root,
            env={
                "PATH": os.defpath,
                "PYTHONPATH": str(_backend_root),
                "PYTHONDONTWRITEBYTECODE": "1",
                "OMP_THREAD_LIMIT": "1",
            },
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(content)
            proc.stdin.close()
            stdout_data = proc.stdout.read(4 * 1024**2 + 1)
            proc.stdout.close()
            try:
                proc.wait(timeout=min(2.0, sub_timeout))
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        except Exception:
            proc.kill()
            proc.wait()
            raise
        if (proc.returncode not in (0, None) and not stdout_data) or len(stdout_data) > 4 * 1024**2:
            failure("document_binary_unsafe", _binary_rejections["document_binary_unsafe"])
        try:
            response = json.loads(stdout_data)
        except (ValueError, UnicodeError):
            response = None
        if not isinstance(response, dict):
            failure("document_binary_unsafe", _binary_rejections["document_binary_unsafe"])
        if "rejection" in response:
            reason = response["rejection"]
            if reason == "document_pdf_pages" and (intake or action == "extract-intake"):
                failure(reason, f"The PDF must contain between 1 and {INTAKE_MAX_PAGES} pages.")
            if not isinstance(reason, str) or reason not in _binary_rejections:
                reason = "document_binary_unsafe"
            failure(reason, _binary_rejections[reason])
        return response
    except subprocess.TimeoutExpired:
        remaining_seconds(15)
        failure("document_parser_timeout", "Document inspection exceeded its time limit.")
    except OSError:
        reject("document_parser_unavailable", "Isolated document inspection is unavailable.", 503)
    finally:
        _parser_slots.release()


def _contains_blocked_pdf_name(definition: str, allowed: frozenset[str] = frozenset()) -> bool:
    position = 0
    while match := _pdf_tokens.search(definition, position):
        token = match.group()
        position = match.end()
        if token == "(":
            # Literal PDF strings may contain nested parentheses and escaped delimiters.
            depth = 1
            while position < len(definition) and depth:
                character = definition[position]
                position += 1
                if character == "\\":
                    position += 1
                elif character == "(":
                    depth += 1
                elif character == ")":
                    depth -= 1
            if depth:
                raise BinaryPolicyError("document_pdf_damaged")
        elif token.startswith("/"):
            name = re.sub(r"#([\da-fA-F]{2})", lambda m: chr(int(m[1], 16)), token[1:])
            if name in _unsafe_pdf_names and name not in allowed:
                return True
    return False


def _check_pdf_container(document, object_limit: int) -> None:
    if document.is_encrypted:
        raise BinaryPolicyError("document_pdf_locked")
    if document.is_repaired:
        raise BinaryPolicyError("document_pdf_damaged")
    if not 0 < len(document) <= MAX_PAGES:
        raise BinaryPolicyError("document_pdf_pages")
    if document.xref_length() > object_limit:
        raise BinaryPolicyError("document_pdf_complexity")
    if document.embfile_count():
        raise BinaryPolicyError("document_pdf_embedded")


def _inspect_pdf(
    document, allowed_objects: dict[int, frozenset[str]] | None = None, *,
    object_limit: int = _pdf_object_limit,
) -> None:
    _check_pdf_container(document, object_limit)
    for xref in range(1, document.xref_length()):
        definition = document.xref_object(xref)
        if len(definition) > _pdf_definition_limit:
            raise BinaryPolicyError("document_pdf_complexity")
        allowed = (allowed_objects or {}).get(xref, frozenset())
        if _contains_blocked_pdf_name(definition, allowed):
            raise BinaryPolicyError("document_pdf_active_content")
    for page in document:
        check_pixels(int(page.rect.width * 2), int(page.rect.height * 2))
        for image in page.get_images(full=True):
            check_pixels(image[2], image[3])


def _remote_link_objects(document, annotation: int) -> tuple[int, int]:
    unsafe = BinaryPolicyError("document_pdf_active_content")

    def object_reference(xref: int, key: str) -> int:
        kind, value = document.xref_get_key(xref, key)
        if kind != "xref":
            raise unsafe
        return int(value.split()[0])

    if document.xref_get_key(annotation, "Subtype") != ("name", "/Link"):
        raise unsafe
    if set(document.xref_get_keys(annotation)) - {
        "Type", "Subtype", "A", "BS", "Border", "H", "Rect", "StructParent", "NM",
    }:
        raise unsafe
    if document.xref_get_key(annotation, "NM")[0] not in {"null", "string"}:
        raise unsafe
    action = object_reference(annotation, "A")
    if (
        document.xref_get_key(action, "S") != ("name", "/GoToR")
        or set(document.xref_get_keys(action)) - {"D", "F", "NewWindow", "S"}
        or document.xref_get_key(action, "D")[0] not in {"string", "name", "array"}
    ):
        raise unsafe
    target = object_reference(action, "F")
    if (
        document.xref_get_key(target, "Type") != ("name", "/Filespec")
        or set(document.xref_get_keys(target)) != {"Type", "F"}
        or document.xref_get_key(target, "F")[0] != "string"
    ):
        raise unsafe
    return action, target


def _remove_passive_remote_links(document) -> bytes | None:
    # Only remove ordinary page links using a standalone remote navigation action.
    # Validate the rebuilt PDF again without exceptions before using it for extraction.
    _check_pdf_container(document, _pdf_object_limit)
    removals = []
    allowed_objects = {}
    for page_number, page in enumerate(document):
        for link in page.get_links():
            if link["xref"] <= 0 or document.xref_get_key(link["xref"], "A/S") != ("name", "/GoToR"):
                continue
            if len(removals) >= 64:
                raise BinaryPolicyError("document_pdf_active_content")
            action, target = _remote_link_objects(document, link["xref"])
            allowed_objects[action] = frozenset({"GoToR"})
            allowed_objects[target] = frozenset({"Filespec"})
            removals.append((page_number, link))
    _inspect_pdf(document, allowed_objects)
    if not removals:
        return None
    for page_number, link in removals:
        # Tagged PDFs can also reference the annotation from the structure tree.
        document.xref_set_key(link["xref"], "A", "null")
        document[page_number].delete_link(link)
    derivative = document.tobytes(garbage=4, deflate=True)
    if len(derivative) > 2 * MAX_FILE_BYTES:
        raise BinaryPolicyError("document_pdf_complexity")
    return derivative


def _allows_synthetic_form_text(document) -> bool:
    _check_pdf_container(document, _static_pdf_object_limit)
    has_script = False
    for xref in range(1, document.xref_length()):
        definition = document.xref_object(xref)
        action = document.xref_get_key(xref, "S")
        is_script = action == ("name", "/JavaScript")
        limit = _static_script_definition_limit if is_script else _pdf_definition_limit
        if len(definition) > limit:
            raise BinaryPolicyError("document_pdf_complexity")
        if _contains_blocked_pdf_name(definition, _static_form_names):
            return False
        if is_script or action == ("name", "/URI"):
            if document.xref_get_key(xref, "Next")[0] != "null":
                raise BinaryPolicyError("document_pdf_active_content")
        has_script |= is_script
    if not has_script:
        return False
    catalog = document.pdf_catalog()
    if document.xref_get_key(catalog, "OpenAction")[0] != "null":
        if document.xref_get_key(catalog, "OpenAction/S") != ("name", "/JavaScript"):
            raise BinaryPolicyError("document_pdf_active_content")
    for page in document:
        check_pixels(int(page.rect.width * 2), int(page.rect.height * 2))
        for image in page.get_images(full=True):
            check_pixels(image[2], image[3])
    return True


def _ocr_pil_image(pil_image, *, intake: bool = False) -> tuple[str, int]:
    """Preprocess an image with Pillow (grayscale + autocontrast) and run local Tesseract OCR via stdin/stdout."""
    import io
    from PIL import ImageOps

    gray = ImageOps.grayscale(pil_image)
    enhanced = ImageOps.autocontrast(gray)
    buf = io.BytesIO()
    enhanced.save(buf, format="PNG", compress_level=1)
    png_bytes = buf.getvalue()

    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "eng", "--oem", "1", "--psm", "3", "tsv"],
        input=png_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PATH": os.defpath, "OMP_THREAD_LIMIT": "1"},
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract exited with {proc.returncode}")

    tsv = proc.stdout.decode("utf-8", errors="replace")
    lines_out: list[str] = []
    current_line: list[str] = []
    last_line_key: tuple[str, str, str] | None = None
    confs: list[int] = []
    for row in tsv.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        word = cols[11].strip()
        if not word:
            continue
        line_key = (cols[1], cols[2], cols[4])
        if last_line_key is not None and line_key != last_line_key and current_line:
            lines_out.append(" ".join(current_line))
            current_line = []
        last_line_key = line_key
        current_line.append(word)
        try:
            conf_val = int(float(cols[10]))
            if conf_val >= 0:
                confs.append(conf_val)
        except ValueError:
            pass
    if current_line:
        lines_out.append(" ".join(current_line))

    text = "\n".join(lines_out)
    avg_conf = round(sum(confs) / len(confs)) if confs else (85 if text.strip() else 0)
    return text, max(0, min(100, avg_conf if text.strip() else 0))


def _extract_image_frames_ocr(content: bytes, *, intake: bool = False) -> dict:
    """Extract text from standalone image formats (PNG/JPG/BMP/WEBP/multi-frame TIFF) via Pillow + pytesseract."""
    import io
    from PIL import Image, ImageSequence

    pages: dict[int, str] = {}
    page_methods: dict[int, str] = {}
    confidences: list[int] = []
    with Image.open(io.BytesIO(content)) as img:
        for idx, frame in enumerate(ImageSequence.Iterator(img), 1):
            if idx > MAX_PAGES:
                raise BinaryPolicyError("document_image_pages")
            check_pixels(frame.width, frame.height)
            try:
                text, conf = _ocr_pil_image(frame, intake=intake)
            except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
                text, conf = "", 0
            lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
            cleaned = "\n".join(line for line in lines if line)[:16000]
            pages[idx] = cleaned
            page_methods[idx] = "ocr"
            confidences.append(conf if cleaned else 0)
    avg_conf = round(sum(confidences) / len(confidences)) if confidences else 0
    return {
        "pageCount": len(pages),
        "pages": pages,
        "ocr": True,
        "confidence": avg_conf,
        "extractionMethod": "ocr",
        "pageMethods": page_methods,
    }


def _extract_text(document, *, text_only: bool = False, intake: bool = False) -> dict:
    pages = {}
    page_methods: dict[int, str] = {}
    ocr = False
    native_used = False
    ocr_confidences: list[int] = []
    for number, page in enumerate(document, 1):
        value = page.get_text() or ""
        images = page.get_images() if document.is_pdf and not text_only else []
        readable_chars = sum(c.isprintable() and not c.isspace() for c in value) if intake else len(value.strip())
        if not text_only and readable_chars < 30 and (images or not document.is_pdf):
            ocr = True
            ocr_text = ""
            page_conf = 0
            import pymupdf
            from PIL import Image

            dpi = 200
            scale = dpi / 72
            check_pixels(round(page.rect.width * scale), round(page.rect.height * scale))
            pix = None
            try:
                pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
                with Image.frombytes("L", (pix.width, pix.height), pix.samples) as image:
                    del pix
                    pix = None
                    ocr_text, page_conf = _ocr_pil_image(image, intake=intake)
            except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
                if pix is not None:
                    del pix
                    pix = None
                if not intake:
                    try:
                        ocr_text = page.get_textpage_ocr().extractText() or ""
                        page_conf = 94 if ocr_text.strip() else 0
                    except (RuntimeError, ValueError, OSError):
                        pass
            if value.strip() and len(value.strip()) >= len(ocr_text.strip()):
                native_used = True
                page_methods[number] = "native" if intake else "ocr"
            else:
                value = ocr_text
                page_methods[number] = "ocr"
            ocr_confidences.append(page_conf if value.strip() else 0)
        else:
            native_used = True
            page_methods[number] = "native"
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.splitlines()]
        pages[number] = "\n".join(line for line in lines if line)[:16000]
    ocr = "ocr" in page_methods.values()
    if ocr and native_used:
        extraction_method = "hybrid"
    elif ocr:
        extraction_method = "ocr"
    else:
        extraction_method = "native"
    confidence = round(sum(ocr_confidences) / len(ocr_confidences)) if ocr_confidences else 100
    return {
        "pages": pages,
        "ocr": ocr,
        "confidence": confidence,
        "extractionMethod": extraction_method,
        "pageMethods": page_methods,
    }


def _main() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (10, 11))
    resource.setrlimit(resource.RLIMIT_AS, (768 * 1024**2, 768 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))

    extension, action, *options = sys.argv[1:]
    # These bindings belong only to this one-shot isolated parser process.
    global MAX_FILE_BYTES, MAX_PAGES
    if "intake-limits" in options:
        options.remove("intake-limits")
        MAX_FILE_BYTES, MAX_PAGES = INTAKE_FILE_BYTES, INTAKE_MAX_PAGES
    content = sys.stdin.buffer.read(MAX_FILE_BYTES + 1)
    if not 0 < len(content) <= MAX_FILE_BYTES:
        raise ValueError("Document size")
    with ExitStack() as stack:
        preview_only = False
        static_text = False
        if extension == ".pdf":
            import pymupdf

            document = stack.enter_context(
                pymupdf.open(stream=content, filetype="pdf")
            )
            static_text = options == ["static-form"] and _allows_synthetic_form_text(document)
            if static_text:
                # The only product of this path is plain text in the isolated child.
                # Never render, execute actions, resolve links, or expose original bytes.
                preview_only = True
            else:
                derivative = _remove_passive_remote_links(document)
                if derivative is not None:
                    document = stack.enter_context(pymupdf.open(stream=derivative, filetype="pdf"))
                    _inspect_pdf(document)
                    preview_only = True
            result = {"pageCount": len(document), "previewOnly": preview_only}
            if action == "preview":
                result["text"] = "\n".join(document[p].get_text()[:16000] for p in range(min(3, len(document))))
            if action in {"extract", "extract-fixture", "extract-intake"}:
                result.update(_extract_text(
                    document, text_only=static_text, intake=action != "extract",
                ))
        else:
            result = {"previewOnly": False}
            if action in {"extract", "extract-fixture", "extract-intake"}:
                result.update(_extract_image_frames_ocr(content, intake=action != "extract"))
            else:
                from PIL import Image, ImageSequence
                import io

                with Image.open(io.BytesIO(content)) as img:
                    frames = 0
                    for frame in ImageSequence.Iterator(img):
                        frames += 1
                        if frames > MAX_PAGES:
                            raise BinaryPolicyError("document_image_pages")
                        check_pixels(frame.width, frame.height)
                    result["pageCount"] = frames
                if action == "preview":
                    ocr_res = _extract_image_frames_ocr(content)
                    result["text"] = "\n".join(ocr_res["pages"].values())[:16000]
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        _main()
    except BinaryPolicyError as exc:
        sys.stdout.write(json.dumps({"rejection": str(exc)}))
    except Exception:
        sys.exit(2)
    sys.stdout.flush()
    os._exit(0)  # No interpreter finalizers are needed after the isolated result is flushed.
