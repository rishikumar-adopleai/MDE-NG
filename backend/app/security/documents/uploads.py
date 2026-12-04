from pathlib import PurePosixPath

from fastapi import UploadFile

from app.security.documents.budget import document_budget, remaining_seconds

from app.security.documents.policy import (
    CLINICAL_EXTENSIONS,
    intake_file_limit,
    INTAKE_BATCH_BYTES,
    MAX_FILE_BYTES,
    MAX_MEMBERS,
    archive_documents,
    canonical_name,
    reject,
    safe_filename,
    validate_document,
)
from app.security.documents.storage import InspectedDocument, inspect_original


def _read(file: UploadFile, cap: int) -> bytes:
    content = file.file.read(cap + 1)
    if len(content) > cap:
        reject("document_size", "The source file exceeds the size limit.", 413)
    return content


def clinical_upload(file: UploadFile) -> InspectedDocument:
    return inspect_original(
        file.filename or "", _read(file, MAX_FILE_BYTES), file.content_type,
        synthetic=True, allowed=CLINICAL_EXTENSIONS,
    )


@document_budget(intake=True)
def intake_uploads(
    file: UploadFile | None, files: list[UploadFile] | None, *, synthetic: bool,
) -> list[InspectedDocument]:
    if not synthetic:
        reject("document_attestation", "Confirm that the document contains no real claimant records.")
    uploads = ([file] if file is not None else []) + (files or [])
    if len(uploads) > MAX_MEMBERS:
        reject("document_batch_count", "Too many source files were selected.", 413)
    inspected = []
    raw_names, evidence_names = set(), set()
    received, expanded = 0, 0
    for upload in uploads:
        remaining_seconds(60)
        name = safe_filename(upload.filename or "")
        key = canonical_name(name)
        if key in raw_names:
            reject("document_name_collision", "Source file names must be unique within an upload.")
        raw_names.add(key)
        extension = PurePosixPath(name).suffix.lower()
        cap = intake_file_limit(extension)
        contents = _read(upload, min(cap, INTAKE_BATCH_BYTES - received))
        received += len(contents)
        if extension == ".zip":
            validate_document(name, contents, upload.content_type, intake=True, allowed=frozenset({".zip"}))
            members = [(member_name, data, None) for member_name, data in archive_documents(contents, intake=True)]
            inspect_original(name, contents, upload.content_type, synthetic=synthetic,
                             intake=True, allowed=frozenset({".zip"}))
        else:
            members = [(name, contents, upload.content_type)]
        for member_name, data, mime in members:
            remaining_seconds(60)
            expanded += len(data)
            if expanded > INTAKE_BATCH_BYTES or len(inspected) >= MAX_MEMBERS:
                reject("document_batch_size", "The upload exceeds the document batch limit.", 413)
            identity = canonical_name(member_name)
            if identity in evidence_names:
                reject("document_name_collision", "Source file names must be unique within an upload.")
            evidence_names.add(identity)
            inspected.append(inspect_original(member_name, data, mime, synthetic=synthetic, intake=True))
    remaining_seconds(60)
    return inspected
