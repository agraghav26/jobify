"""Local resume-extraction tests; no active database or live service is used."""

from __future__ import annotations

import io
import sys
import zipfile

import pytest

from autofill.resume_extraction import (
    DOCX_MEDIA_TYPE,
    PDF_MEDIA_TYPE,
    extract_resume_suggestions,
)


def _docx_bytes(lines: list[str]) -> bytes:
    import docx

    document = docx.Document()
    for line in lines:
        document.add_paragraph(line)
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def _pdf_bytes(lines: list[str], *, encrypted: bool = False) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})
    })
    operators = [b"BT /F1 11 Tf 50 750 Td"]
    for index, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if index:
            operators.append(b"0 -16 Td")
        operators.append(f"({escaped}) Tj".encode("latin-1"))
    operators.append(b"ET")
    stream = DecodedStreamObject()
    stream.set_data(b" ".join(operators))
    page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("fixture-password")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _pdf_with_large_compressed_stream() -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    stream = DecodedStreamObject()
    stream.set_data(b"q\n" + (b" " * (3 * 1024 * 1024)) + b"\nQ")
    page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _pdf_with_large_ascii85_stream() -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import EncodedStreamObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    stream = EncodedStreamObject()
    stream._data = b"<~" + (b"z" * 600_000) + b"~>"
    stream[NameObject("/Filter")] = NameObject("/ASCII85Decode")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _docx_expansion_bomb_bytes() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", b"x" * (51 * 1024 * 1024))
    return output.getvalue()


def _by_path(result: dict) -> dict[str, list]:
    values: dict[str, list] = {}
    for suggestion in result["suggestions"]:
        values.setdefault(suggestion["field_path"], []).append(suggestion["value"])
    return values


def test_docx_yields_only_reviewable_deterministic_profile_candidates():
    content = _docx_bytes([
        "Email: ada@example.test",
        "Phone: +91 98765 43210",
        "LinkedIn: https://www.linkedin.com/in/ada-lovelace",
        "GitHub: https://github.com/ada",
        "Portfolio: https://ada.example.test",
        "SKILLS",
        "Python, FastAPI | SQLite",
        "WORK EXPERIENCE",
        "Example Labs | Senior Engineer | Bengaluru | January 2022 | Present",
        "EDUCATION",
        "Example University | B.Tech | Computer Science | Pune | 08/2017 | 2021-05",
        "CERTIFICATIONS",
        "Cloud Practitioner | Example Cloud | May 2024 | 2027-05",
        "Eligibility: authorised; sponsorship not required",
        "Expected compensation: 100000",
    ])

    first = extract_resume_suggestions(content, DOCX_MEDIA_TYPE)
    second = extract_resume_suggestions(content, DOCX_MEDIA_TYPE)

    assert first == second
    assert first["status"] == "ready"
    assert first["reason_code"] is None
    values = _by_path(first)
    assert values["contact.email"] == ["ada@example.test"]
    assert values["contact.phone"] == ["+919876543210"]
    assert values["links.linkedin"] == ["https://www.linkedin.com/in/ada-lovelace"]
    assert values["links.github"] == ["https://github.com/ada"]
    assert values["links.portfolio"] == ["https://ada.example.test"]
    assert values["skills"] == ["Python", "FastAPI", "SQLite"]
    assert values["employment"] == [{
        "employer": "Example Labs",
        "title": "Senior Engineer",
        "start_date": "2022-01",
        "location": "Bengaluru",
        "current": True,
    }]
    assert "end_date" not in values["employment"][0]
    assert values["education"][0]["start_date"] == "2017-08"
    assert values["education"][0]["end_date"] == "2021-05"
    assert values["certifications"][0]["issued_date"] == "2024-05"
    assert not any(
        suggestion["field_path"].startswith((
            "eligibility", "compensation", "screening_answers", "sensitive_facts",
        ))
        for suggestion in first["suggestions"]
    )
    assert all(item["review_state"] == "unapproved" for item in first["suggestions"])
    assert all(set(item["provenance"]) == {
        "source", "locator", "evidence_sha256", "extractor_version"
    } for item in first["suggestions"])
    assert "ada@example.test" not in repr([
        item["provenance"] for item in first["suggestions"]
    ])


def test_common_multiline_docx_layout_yields_cautious_profile_suggestions():
    result = extract_resume_suggestions(
        _docx_bytes([
            "Ada Byron Lovelace",
            "Senior Software Engineer",
            (
                "ada@example.test | +91 98765 43210 | "
                "linkedin.com/in/ada-lovelace | www.github.com/ada-lovelace"
            ),
            "WORK EXPERIENCE",
            "Example Labs",
            "Senior Software Engineer, January 2022 – Present",
            "• Built a system that is deliberately not a profile description.",
            "EDUCATION",
            "Example Institute (Example University), Pune, India",
            "Bachelor of Technology Computer Science August 2017 – May 2021",
            "CERTIFICATIONS",
            "Cloud Practitioner",
            "Example Cloud, May 2024",
            "Eligibility: authorised; sponsorship not required",
            "Expected compensation: 100000",
        ]),
        DOCX_MEDIA_TYPE,
    )

    assert result["status"] == "ready"
    assert result["extractor_version"] == 2
    values = _by_path(result)
    assert values["identity.first_name"] == ["Ada"]
    assert values["identity.middle_name"] == ["Byron"]
    assert values["identity.last_name"] == ["Lovelace"]
    assert values["links.linkedin"] == ["https://linkedin.com/in/ada-lovelace"]
    assert values["links.github"] == ["https://www.github.com/ada-lovelace"]
    assert values["employment"] == [{
        "employer": "Example Labs",
        "title": "Senior Software Engineer",
        "start_date": "2022-01",
        "current": True,
    }]
    assert values["education"] == [{
        "institution": "Example Institute (Example University)",
        "degree": "Bachelor of Technology",
        "field_of_study": "Computer Science",
        "location": "Pune, India",
        "start_date": "2017-08",
        "end_date": "2021-05",
    }]
    assert values["certifications"] == [{
        "name": "Cloud Practitioner",
        "issuer": "Example Cloud",
        "issued_date": "2024-05",
    }]
    assert "deliberately not a profile description" not in repr(result)
    assert "authorised" not in repr(result)
    assert "100000" not in repr(result)
    assert all(item["review_state"] == "unapproved" for item in result["suggestions"])
    assert all(
        item["confidence"] == "medium"
        for item in result["suggestions"]
        if item["field_path"] in {
            "identity.first_name", "identity.middle_name", "identity.last_name",
            "employment", "education", "certifications",
        }
    )


def test_common_multiline_text_pdf_layout_is_supported_without_ocr_or_inference():
    result = extract_resume_suggestions(
        _pdf_bytes([
            "Grace Hopper",
            "Software Engineer",
            "grace@example.test | github.com/grace-hopper",
            "EXPERIENCE",
            "Example Navy Lab",
            "Software Engineer, Arlington, VA, January 1944 - December 1946",
            "EDUCATION",
            "Example University, New York, USA",
            "Master of Science Mathematics September 1930 - June 1934",
        ]),
        PDF_MEDIA_TYPE,
    )

    values = _by_path(result)
    assert values["identity.first_name"] == ["Grace"]
    assert values["identity.last_name"] == ["Hopper"]
    assert values["links.github"] == ["https://github.com/grace-hopper"]
    assert values["employment"][0]["end_date"] == "1946-12"
    assert values["employment"][0]["current"] is False
    assert values["employment"][0]["location"] == "Arlington, VA"
    assert values["education"][0]["field_of_study"] == "Mathematics"
    assert values["education"][0]["location"] == "New York, USA"


def test_multiline_layout_accepts_period_after_abbreviated_months():
    result = extract_resume_suggestions(
        _docx_bytes([
            "WORK EXPERIENCE",
            "Example Labs",
            "Senior Engineer, Nov. 2022 – Present.",
            "Other Engines Pvt. Ltd.",
            "Engineer, Dec. 2020 – Jan. 2022",
            "EDUCATION",
            "Example Institute, Pune, India",
            "Bachelor of Technology Computer Science Aug. 2016 – May. 2020",
        ]),
        DOCX_MEDIA_TYPE,
    )

    values = _by_path(result)
    assert values["employment"] == [
        {
            "employer": "Example Labs",
            "title": "Senior Engineer",
            "start_date": "2022-11",
            "current": True,
        },
        {
            "employer": "Other Engines Pvt. Ltd.",
            "title": "Engineer",
            "start_date": "2020-12",
            "end_date": "2022-01",
            "current": False,
        },
    ]
    assert values["education"][0]["start_date"] == "2016-08"
    assert values["education"][0]["end_date"] == "2020-05"


def test_explicit_name_label_is_supported_but_conflicting_names_are_skipped():
    explicit = extract_resume_suggestions(
        _docx_bytes(["Full Name: Grace Brewster Murray Hopper"]),
        DOCX_MEDIA_TYPE,
    )
    conflict = extract_resume_suggestions(
        _docx_bytes([
            "Name: Ada Lovelace",
            "Full Name: Grace Hopper",
            "Email: applicant@example.test",
        ]),
        DOCX_MEDIA_TYPE,
    )

    explicit_values = _by_path(explicit)
    assert explicit_values["identity.first_name"] == ["Grace"]
    assert explicit_values["identity.middle_name"] == ["Brewster Murray"]
    assert explicit_values["identity.last_name"] == ["Hopper"]
    assert all(
        item["confidence"] == "high" for item in explicit["suggestions"]
    )
    assert not any(
        item["field_path"].startswith("identity.")
        for item in conflict["suggestions"]
    )
    assert "identity_name_requires_manual_review" in conflict["warnings"]


def test_header_titles_and_uncorroborated_name_like_lines_do_not_become_identity():
    title = extract_resume_suggestions(
        _docx_bytes(["Senior Software Engineer", "Email: person@example.test"]),
        DOCX_MEDIA_TYPE,
    )
    uncorroborated = extract_resume_suggestions(
        _docx_bytes(["Ada Lovelace", "SUMMARY", "Experienced mathematician"]),
        DOCX_MEDIA_TYPE,
    )

    assert not any(
        item["field_path"].startswith("identity.") for item in title["suggestions"]
    )
    assert not any(
        item["field_path"].startswith("identity.")
        for item in uncorroborated["suggestions"]
    )
    assert "identity_name_requires_manual_review" in uncorroborated["warnings"]


@pytest.mark.parametrize(
    "header",
    [
        "Acme Technologies",
        "Chief Executive Officer",
        "Machine Learning",
        "John Doe Jr.",
    ],
)
def test_adversarial_company_title_and_suffix_headers_are_not_identity(header):
    result = extract_resume_suggestions(
        _docx_bytes([header, "Email: john.doe@example.test"]),
        DOCX_MEDIA_TYPE,
    )

    assert not any(
        item["field_path"].startswith("identity.") for item in result["suggestions"]
    )


def test_header_name_requires_name_corrobation_but_explicit_label_does_not():
    heuristic = extract_resume_suggestions(
        _docx_bytes(["Ada Lovelace", "Email: careers@example.test"]),
        DOCX_MEDIA_TYPE,
    )
    explicit = extract_resume_suggestions(
        _docx_bytes(["Acme Technologies", "Name: Ada Lovelace"]),
        DOCX_MEDIA_TYPE,
    )

    assert not any(
        item["field_path"].startswith("identity.")
        for item in heuristic["suggestions"]
    )
    assert _by_path(explicit)["identity.first_name"] == ["Ada"]


def test_ambiguous_multiline_records_and_non_profile_urls_warn_and_stay_manual():
    result = extract_resume_suggestions(
        _docx_bytes([
            "EXPERIENCE",
            "Example Labs",
            "VP, Engineering, January 2022 – Present",
            "Another Lab",
            "Led migrations January 2020 – December 2021",
            "EDUCATION",
            "Example University",
            "Computer Science January 2017 – May 2021",
            "CERTIFICATIONS",
            "Cloud Practitioner",
            "Example Cloud without an issue month",
            "CONTACT",
            "github.com/example/repository",
            "www.github.com/pricing",
            "linkedin.com/company/example",
            "https://evil.linkedin.com/in/not-an-applicant",
            "http://github.com/not-normalized-from-http",
        ]),
        DOCX_MEDIA_TYPE,
    )

    values = _by_path(result)
    assert values["employment"] == [{
        "employer": "Example Labs",
        "title": "VP, Engineering",
        "start_date": "2022-01",
        "current": True,
    }]
    assert "location" not in values["employment"][0]
    assert "education" not in values
    assert "certifications" not in values
    assert "links.github" not in values
    assert "links.linkedin" not in values
    assert {
        "employment_entries_require_manual_review",
        "education_entries_require_manual_review",
        "certifications_entries_require_manual_review",
    }.issubset(set(result["warnings"]))


def test_title_first_and_unknown_uppercase_layouts_are_not_silently_swapped():
    title_first = extract_resume_suggestions(
        _docx_bytes([
            "EXPERIENCE",
            "Senior Software Engineer",
            "Example Labs, January 2022 – Present",
        ]),
        DOCX_MEDIA_TYPE,
    )
    uppercase_boundary = extract_resume_suggestions(
        _docx_bytes([
            "EXPERIENCE",
            "CAREER HIGHLIGHTS",
            "Senior Software Engineer, January 2022 – Present",
        ]),
        DOCX_MEDIA_TYPE,
    )

    for result in (title_first, uppercase_boundary):
        assert "employment" not in _by_path(result)


def test_ambiguous_comma_qualifier_is_not_inferred_as_location():
    result = extract_resume_suggestions(
        _docx_bytes([
            "EXPERIENCE",
            "Example Labs",
            "Senior Engineer, Platform, January 2022 – Present",
        ]),
        DOCX_MEDIA_TYPE,
    )

    employment = _by_path(result)["employment"][0]
    assert employment["title"] == "Senior Engineer, Platform"
    assert "location" not in employment


def test_profile_link_punctuation_is_clean_and_nested_query_links_are_rejected():
    result = extract_resume_suggestions(
        _docx_bytes([
            "CONTACT",
            "LinkedIn: linkedin.com/in/ada-lovelace.",
            "GitHub: www.github.com/ada-lovelace).",
            "Website: https://example.test/?next=(https://linkedin.com/in/nested-user)",
            "Portfolio: https://example.test/?next=(www.github.com/nested-user)",
            "Website: https://example.test/?redirect=( https://github.com/spaced-nested)",
        ]),
        DOCX_MEDIA_TYPE,
    )

    values = _by_path(result)
    assert values["links.linkedin"] == ["https://linkedin.com/in/ada-lovelace"]
    assert values["links.github"] == ["https://www.github.com/ada-lovelace"]
    assert "nested-user" not in repr([
        item for item in result["suggestions"]
        if item["field_path"] in {"links.linkedin", "links.github"}
    ])


def test_unlabeled_work_status_and_visa_values_are_not_skills():
    result = extract_resume_suggestions(
        _docx_bytes([
            "SKILLS",
            (
                "Python, FastAPI, US Citizen, Green Card, Permanent Resident, "
                "Open Work Permit, H-1B Visa Holder, L1 Visa, B1/B2, F-1, EAD, OPT, "
                "CPT, Right to Work, Work Authorized"
            ),
        ]),
        DOCX_MEDIA_TYPE,
    )

    assert _by_path(result)["skills"] == ["Python", "FastAPI"]


def test_single_month_certification_accepts_one_terminal_period():
    result = extract_resume_suggestions(
        _docx_bytes([
            "CERTIFICATIONS",
            "Cloud Practitioner",
            "Example Cloud, May 2024.",
        ]),
        DOCX_MEDIA_TYPE,
    )

    assert _by_path(result)["certifications"] == [{
        "name": "Cloud Practitioner",
        "issuer": "Example Cloud",
        "issued_date": "2024-05",
    }]


def test_three_line_year_only_and_graduation_only_layouts_remain_manual():
    result = extract_resume_suggestions(
        _docx_bytes([
            "EXPERIENCE",
            "Example Labs",
            "Senior Engineer",
            "January 2022 – Present",
            "EDUCATION",
            "Example University",
            "Bachelor of Science Computer Science",
            "Graduated May 2021",
            "CERTIFICATIONS",
            "Cloud Practitioner",
            "Example Cloud, 2024",
        ]),
        DOCX_MEDIA_TYPE,
    )

    values = _by_path(result)
    assert "employment" not in values
    assert "education" not in values
    assert "certifications" not in values
    assert {
        "employment_entries_require_manual_review",
        "education_entries_require_manual_review",
        "certifications_entries_require_manual_review",
    }.issubset(set(result["warnings"]))


def test_embedded_eligibility_values_are_never_parsed_as_repeatable_facts():
    result = extract_resume_suggestions(
        _docx_bytes([
            "EXPERIENCE",
            "Example Labs | Engineer | Sponsorship: not required | 2022-01 | Present",
            "EDUCATION",
            "Example University | B.Tech | Citizenship: Indian | 2018-08 | 2022-05",
            "CERTIFICATIONS",
            "Legal declaration | Example Authority | May 2024",
        ]),
        DOCX_MEDIA_TYPE,
    )

    assert not any(
        item["field_path"] in {"employment", "education", "certifications"}
        for item in result["suggestions"]
    )
    assert "not required" not in repr(result)
    assert "Indian" not in repr(result)


def test_local_phone_is_not_given_an_inferred_country_code():
    result = extract_resume_suggestions(
        _docx_bytes(["Phone: 98765 43210"]), DOCX_MEDIA_TYPE
    )

    assert "contact.phone" not in _by_path(result)
    assert "local_phone_requires_manual_country_code" in result["warnings"]


def test_ambiguous_repeat_sections_remain_manual_and_never_become_facts():
    result = extract_resume_suggestions(
        _docx_bytes([
            "EXPERIENCE",
            "Example Corp - Engineer from 2020 until recently",
            "EDUCATION",
            "A university degree",
            "CERTIFICATIONS",
            "A certificate without an issue month",
        ]),
        DOCX_MEDIA_TYPE,
    )

    assert result["status"] == "ready"
    assert result["suggestions"] == []
    assert {
        "employment_entries_require_manual_review",
        "education_entries_require_manual_review",
        "certifications_entries_require_manual_review",
        "no_supported_facts_found",
    }.issubset(set(result["warnings"]))


def test_eligibility_and_contact_labels_terminate_a_skills_section():
    result = extract_resume_suggestions(
        _docx_bytes([
            "Email: safe@example.test",
            "SKILLS",
            "Python",
            "SQLite; Sponsorship: not required",
            "Eligibility: authorised; sponsorship not required",
            "Salary: 100000",
            "Citizenship: Indian",
            "Date of birth: 1990-01-01",
        ]),
        DOCX_MEDIA_TYPE,
    )

    values = _by_path(result)
    assert values["skills"] == ["Python", "SQLite"]
    assert values["contact.email"] == ["safe@example.test"]
    assert "authorised" not in repr(result)
    assert "100000" not in repr(result)
    assert "Indian" not in repr(result)
    assert "1990-01-01" not in repr(result)


def test_reference_contacts_are_not_proposed_as_applicant_contacts():
    result = extract_resume_suggestions(
        _docx_bytes([
            "ADA LOVELACE",
            "Email: applicant@example.test",
            "Phone: +91 98765 43210",
            "WORK EXPERIENCE",
            "Example Labs | Engineer | 2022-01 | Present",
            "REFERENCES",
            "Email: referee@example.test",
            "Phone: +44 7700 900123",
            "LinkedIn: https://www.linkedin.com/in/referee",
        ]),
        DOCX_MEDIA_TYPE,
    )

    values = _by_path(result)
    assert values["contact.email"] == ["applicant@example.test"]
    assert values["contact.phone"] == ["+919876543210"]
    assert "referee@example.test" not in repr(result)
    assert "+447700900123" not in repr(result)
    assert "linkedin.com/in/referee" not in repr(result)


def test_text_pdf_is_extracted_locally_and_scanned_pdf_is_explicit():
    text_result = extract_resume_suggestions(
        _pdf_bytes(["Email: grace@example.test", "SKILLS", "Python, SQL"]),
        PDF_MEDIA_TYPE,
    )
    blank_result = extract_resume_suggestions(_pdf_bytes([]), PDF_MEDIA_TYPE)

    assert text_result["status"] == "ready"
    assert _by_path(text_result)["contact.email"] == ["grace@example.test"]
    assert _by_path(text_result)["skills"] == ["Python", "SQL"]
    assert blank_result["status"] == "unsupported"
    assert blank_result["reason_code"] == "pdf_no_extractable_text"


def test_encrypted_pdf_is_never_opened_or_guessed():
    result = extract_resume_suggestions(
        _pdf_bytes(["Email: private@example.test"], encrypted=True),
        PDF_MEDIA_TYPE,
    )

    assert result["status"] == "unsupported"
    assert result["reason_code"] == "pdf_encrypted"
    assert result["suggestions"] == []


@pytest.mark.parametrize(
    ("content", "media_type", "reason_code"),
    [
        (b"%PDF-1.7\nmalformed\n%%EOF", PDF_MEDIA_TYPE, "pdf_parse_failed"),
        (b"PK\x03\x04malformed", DOCX_MEDIA_TYPE, "docx_container_invalid"),
    ],
)
def test_malformed_documents_fail_with_sanitized_reason_codes(
    content, media_type, reason_code
):
    result = extract_resume_suggestions(content, media_type)

    assert result["status"] == "failed"
    assert result["reason_code"] == reason_code
    assert result["suggestions"] == []


def test_pdf_stream_is_bounded_inside_the_isolated_worker():
    result = extract_resume_suggestions(
        _pdf_with_large_compressed_stream(), PDF_MEDIA_TYPE
    )

    assert result["status"] == "failed"
    assert result["reason_code"] == "pdf_stream_limit_exceeded"
    assert result["suggestions"] == []


def test_ascii85_and_auxiliary_streams_use_the_parser_wide_decode_cap():
    result = extract_resume_suggestions(
        _pdf_with_large_ascii85_stream(),
        PDF_MEDIA_TYPE,
    )

    assert result["status"] == "failed"
    assert result["reason_code"] == "pdf_stream_limit_exceeded"
    assert result["suggestions"] == []


def test_parser_timeout_fails_closed_without_exposing_document_or_environment(monkeypatch):
    import autofill.resume_extraction as extraction

    captured: dict = {}

    def fake_worker(command, content, **kwargs):
        captured.update({"command": command, "content": content, **kwargs})
        return b"", -9, "timeout"

    monkeypatch.setattr(extraction, "_run_bounded_worker", fake_worker)
    result = extract_resume_suggestions(
        b"%PDF-timeout\n%%EOF",
        PDF_MEDIA_TYPE,
    )

    assert result["status"] == "failed"
    assert result["reason_code"] == "pdf_extraction_timeout"
    assert captured["command"][1:3] == ["-I", "-u"]
    assert captured["env"]["PATH"].endswith(".jobify-no-external-decoders")
    assert captured["content"] == b"%PDF-timeout\n%%EOF"


def test_worker_runner_enforces_wall_time_and_streaming_output_bounds(tmp_path):
    import autofill.resume_extraction as extraction

    timed_output, _returncode, timed_failure = extraction._run_bounded_worker(
        [sys.executable, "-I", "-u", "-c", "import time; time.sleep(30)"],
        b"",
        cwd=str(tmp_path),
        env={"PATH": str(tmp_path / "no-executables")},
        timeout=0.05,
    )
    assert timed_output == b""
    assert timed_failure == "timeout"

    script = (
        "import sys; sys.stdin.buffer.read(); "
        "sys.stdout.buffer.write(b'x' * (3 * 1024 * 1024)); "
        "sys.stdout.buffer.flush()"
    )
    output, _returncode, output_failure = extraction._run_bounded_worker(
        [sys.executable, "-I", "-u", "-c", script],
        b"input",
        cwd=str(tmp_path),
        env={"PATH": str(tmp_path / "no-executables")},
        timeout=2,
    )
    assert len(output) == extraction.MAX_WORKER_OUTPUT_BYTES + 1
    assert output_failure == "output_too_large"


def test_concurrent_extraction_fails_fast_instead_of_starting_another_worker():
    import autofill.resume_extraction as extraction

    assert extraction._EXTRACTION_SLOT.acquire(blocking=False)
    try:
        result = extract_resume_suggestions(
            b"%PDF-busy\n%%EOF",
            PDF_MEDIA_TYPE,
        )
    finally:
        extraction._EXTRACTION_SLOT.release()

    assert result["status"] == "failed"
    assert result["reason_code"] == "resume_extraction_busy"


def test_docx_expansion_is_rejected_inside_the_isolated_worker():
    content = _docx_expansion_bomb_bytes()
    assert len(content) < 100_000

    result = extract_resume_suggestions(content, DOCX_MEDIA_TYPE)

    assert result["status"] == "failed"
    assert result["reason_code"] == "docx_expanded_content_too_large"
    assert result["suggestions"] == []


@pytest.mark.parametrize("media_type", ["text/plain", "", "image/png"])
def test_unsupported_media_type_fails_closed(media_type):
    result = extract_resume_suggestions(b"not a managed document", media_type)

    assert result["status"] == "unsupported"
    assert result["reason_code"] == "resume_media_type_unsupported"
    assert result["suggestions"] == []
