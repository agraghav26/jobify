"""Resource-isolated PDF and DOCX text extraction worker.

The parent sends one verified managed document on stdin and an allowlisted media
type as argv[1].  This process applies POSIX resource limits before importing a
document parser, emits one bounded JSON response, and never receives the parent
environment or a document filesystem path.
"""

from __future__ import annotations

import io
import json
import os
import sys


PDF_MEDIA_TYPE = "application/pdf"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_DOCX_ENTRIES = 2_000
MAX_DOCX_EXPANDED_BYTES = 50 * 1024 * 1024
MAX_EXTRACTED_CHARS = 250_000
MAX_SOURCE_UNITS = 5_000
MAX_SOURCE_UNIT_CHARS = 2_000
MAX_PDF_PAGES = 50
MAX_PDF_PAGE_STREAM_BYTES = 2 * 1024 * 1024
MAX_PDF_TOTAL_STREAM_BYTES = 10 * 1024 * 1024
MAX_PDF_ALL_DECODED_STREAM_BYTES = 20 * 1024 * 1024
MAX_ADDRESS_SPACE_BYTES = 512 * 1024 * 1024
MAX_CPU_SECONDS = 3
MAX_WORKER_OUTPUT_BYTES = 2 * 1024 * 1024


def _emit(payload: dict) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_WORKER_OUTPUT_BYTES:
        encoded = b'{"ok":false,"reason_code":"resume_worker_output_too_large"}'
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def _apply_resource_limits() -> bool:
    try:
        import resource
    except ImportError:
        return False

    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(
            resource.RLIMIT_CPU,
            (MAX_CPU_SECONDS, MAX_CPU_SECONDS + 1),
        )
        memory_limit = MAX_ADDRESS_SPACE_BYTES
        if sys.platform == "darwin":
            # Apple Silicon reserves a very large virtual address range before
            # user code starts.  Darwin rejects a smaller absolute RLIMIT_AS,
            # so cap growth relative to that already-reserved baseline.
            import ctypes

            class _ProcTaskInfo(ctypes.Structure):
                _fields_ = [
                    ("virtual_size", ctypes.c_uint64),
                    ("resident_size", ctypes.c_uint64),
                    ("total_user", ctypes.c_uint64),
                    ("total_system", ctypes.c_uint64),
                    ("threads_user", ctypes.c_uint64),
                    ("threads_system", ctypes.c_uint64),
                    ("policy", ctypes.c_int32),
                    ("faults", ctypes.c_int32),
                    ("pageins", ctypes.c_int32),
                    ("cow_faults", ctypes.c_int32),
                    ("messages_sent", ctypes.c_int32),
                    ("messages_received", ctypes.c_int32),
                    ("syscalls_mach", ctypes.c_int32),
                    ("syscalls_unix", ctypes.c_int32),
                    ("csw", ctypes.c_int32),
                    ("threadnum", ctypes.c_int32),
                    ("numrunning", ctypes.c_int32),
                    ("priority", ctypes.c_int32),
                ]

            libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            libproc.proc_pidinfo.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint64,
                ctypes.c_void_p,
                ctypes.c_int,
            ]
            libproc.proc_pidinfo.restype = ctypes.c_int
            task_info = _ProcTaskInfo()
            copied = libproc.proc_pidinfo(
                os.getpid(),
                4,  # PROC_PIDTASKINFO
                0,
                ctypes.byref(task_info),
                ctypes.sizeof(task_info),
            )
            if copied != ctypes.sizeof(task_info) or task_info.virtual_size <= 0:
                return False
            memory_limit += int(task_info.virtual_size)

        address_space_limit = getattr(resource, "RLIMIT_AS", None)
        if address_space_limit is None:
            return False
        resource.setrlimit(
            address_space_limit,
            (memory_limit, memory_limit),
        )
        data_limit = getattr(resource, "RLIMIT_DATA", None)
        if data_limit is not None and data_limit != address_space_limit:
            try:
                resource.setrlimit(data_limit, (memory_limit, memory_limit))
            except (OSError, ValueError):
                pass
        nofile = getattr(resource, "RLIMIT_NOFILE", None)
        if nofile is not None:
            current_soft, current_hard = resource.getrlimit(nofile)
            desired = min(32, current_soft, current_hard)
            resource.setrlimit(nofile, (desired, desired))
        return True
    except (OSError, ValueError):
        return False


def _read_bounded_input() -> bytes | None:
    content = sys.stdin.buffer.read(MAX_DOCUMENT_BYTES + 1)
    if not content or len(content) > MAX_DOCUMENT_BYTES:
        return None
    return content


def _clean_text(value: object) -> str:
    return " ".join(str(value or "").split())


class _UnitCollector:
    def __init__(self) -> None:
        self.units: list[list[str]] = []
        self.total_chars = 0

    def add(self, text: object, locator: str) -> str | None:
        cleaned = _clean_text(text)
        if not cleaned:
            return None
        if len(cleaned) > MAX_SOURCE_UNIT_CHARS:
            return "resume_source_unit_too_large"
        if len(self.units) >= MAX_SOURCE_UNITS:
            return "resume_source_unit_limit_exceeded"
        self.total_chars += len(cleaned)
        if self.total_chars > MAX_EXTRACTED_CHARS:
            return "resume_extracted_text_too_large"
        self.units.append([cleaned, locator])
        return None


def _extract_pdf(content: bytes) -> dict:
    try:
        from pypdf import PdfReader, filters
        from pypdf.errors import LimitReachedError
    except ImportError:
        return {"ok": False, "reason_code": "pdf_parser_unavailable"}

    try:
        # Text extraction never needs an external image decoder.  Explicitly
        # disable it even though the parent also supplies a non-executable PATH.
        filters.JBIG2DEC_BINARY = None
        filters.JBIG2_MAX_OUTPUT_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        filters.LZW_MAX_OUTPUT_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        filters.RUN_LENGTH_MAX_OUTPUT_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        filters.ZLIB_MAX_OUTPUT_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        filters.ZLIB_MAX_RECOVERY_INPUT_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        filters.MAX_DECLARED_STREAM_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        filters.MAX_ARRAY_BASED_STREAM_OUTPUT_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        filters.FLATE_MAX_BUFFER_SIZE = MAX_PDF_PAGE_STREAM_BYTES
        filters.FLATE_MAX_ROW_LENGTH = MAX_PDF_PAGE_STREAM_BYTES
        original_decode_stream_data = filters.decode_stream_data
        decoded_stream_bytes = 0

        def bounded_decode_stream_data(stream):
            nonlocal decoded_stream_bytes
            decoded = original_decode_stream_data(stream)
            if len(decoded) > MAX_PDF_PAGE_STREAM_BYTES:
                raise LimitReachedError("Decoded PDF stream exceeded the local limit")
            decoded_stream_bytes += len(decoded)
            if decoded_stream_bytes > MAX_PDF_ALL_DECODED_STREAM_BYTES:
                raise LimitReachedError("Decoded PDF streams exceeded the local budget")
            return decoded

        # EncodedStreamObject imports this function dynamically for every
        # content, form, font, and mapping stream used by text extraction.
        filters.decode_stream_data = bounded_decode_stream_data
        reader = PdfReader(
            io.BytesIO(content),
            strict=False,
            root_object_recovery_limit=5_000,
        )
        if bool(reader.is_encrypted):
            return {"ok": False, "reason_code": "pdf_encrypted"}
        if len(reader.pages) > MAX_PDF_PAGES:
            return {"ok": False, "reason_code": "pdf_page_limit_exceeded"}

        collector = _UnitCollector()
        total_stream_bytes = 0
        for page_number, page in enumerate(reader.pages, 1):
            contents = page.get_contents()
            if contents is not None:
                decoded = contents.get_data()
                decoded_size = len(decoded)
                del decoded
                if decoded_size > MAX_PDF_PAGE_STREAM_BYTES:
                    return {"ok": False, "reason_code": "pdf_page_stream_too_large"}
                total_stream_bytes += decoded_size
                if total_stream_bytes > MAX_PDF_TOTAL_STREAM_BYTES:
                    return {"ok": False, "reason_code": "pdf_total_stream_too_large"}

            extracted = page.extract_text() or ""
            for line_number, raw_line in enumerate(io.StringIO(extracted), 1):
                reason = collector.add(
                    raw_line,
                    f"page:{page_number}.line:{line_number}",
                )
                if reason:
                    return {"ok": False, "reason_code": reason}
        return {"ok": True, "units": collector.units}
    except LimitReachedError:
        return {"ok": False, "reason_code": "pdf_stream_limit_exceeded"}
    except MemoryError:
        return {"ok": False, "reason_code": "pdf_resource_limit_exceeded"}
    except BaseException:
        return {"ok": False, "reason_code": "pdf_parse_failed"}


def _preflight_docx(content: bytes) -> str | None:
    try:
        import zipfile

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_DOCX_ENTRIES:
                return "docx_entry_limit_exceeded"
            if sum(max(0, info.file_size) for info in entries) > MAX_DOCX_EXPANDED_BYTES:
                return "docx_expanded_content_too_large"
            names = {info.filename for info in entries}
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                return "docx_container_invalid"
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
        return "docx_container_invalid"
    return None


def _extract_docx(content: bytes) -> dict:
    preflight_reason = _preflight_docx(content)
    if preflight_reason:
        return {"ok": False, "reason_code": preflight_reason}
    try:
        import docx
    except ImportError:
        return {"ok": False, "reason_code": "docx_parser_unavailable"}

    try:
        document = docx.Document(io.BytesIO(content))
        collector = _UnitCollector()
        for paragraph_number, paragraph in enumerate(document.paragraphs, 1):
            for line_number, raw_line in enumerate(io.StringIO(paragraph.text), 1):
                reason = collector.add(
                    raw_line,
                    f"paragraph:{paragraph_number}.line:{line_number}",
                )
                if reason:
                    return {"ok": False, "reason_code": reason}
        for table_number, table in enumerate(document.tables, 1):
            for row_number, row in enumerate(table.rows, 1):
                cells = [_clean_text(cell.text) for cell in row.cells]
                reason = collector.add(
                    " | ".join(cell for cell in cells if cell),
                    f"table:{table_number}.row:{row_number}",
                )
                if reason:
                    return {"ok": False, "reason_code": reason}
        return {"ok": True, "units": collector.units}
    except MemoryError:
        return {"ok": False, "reason_code": "docx_resource_limit_exceeded"}
    except BaseException:
        return {"ok": False, "reason_code": "docx_parse_failed"}


def main() -> int:
    if not _apply_resource_limits():
        _emit({"ok": False, "reason_code": "resume_isolation_unavailable"})
        return 0
    if len(sys.argv) != 2 or sys.argv[1] not in {PDF_MEDIA_TYPE, DOCX_MEDIA_TYPE}:
        _emit({"ok": False, "reason_code": "resume_bytes_invalid"})
        return 0
    content = _read_bounded_input()
    if content is None:
        _emit({"ok": False, "reason_code": "resume_bytes_invalid"})
        return 0
    payload = (
        _extract_pdf(content)
        if sys.argv[1] == PDF_MEDIA_TYPE
        else _extract_docx(content)
    )
    _emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
