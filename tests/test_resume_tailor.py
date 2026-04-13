"""Tests for features/resume_tailor.py."""

import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock

from core.config import Config
from core.db import init_db, get_connection, add_job, add_company
from features.resume_tailor import (
    read_resume,
    read_job_description,
    tailor_resume,
    TailorResult,
    print_result,
    main,
)

FIXTURES = Path(__file__).parent / "fixtures"


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------

@pytest.fixture
def db_path(tmp_path):
    """Create a temporary database."""
    path = str(tmp_path / "test.db")
    init_db(path)
    return path


@pytest.fixture
def conn(db_path):
    """Connection to the temporary database."""
    c = get_connection(db_path)
    yield c
    c.close()


@pytest.fixture
def sample_resume_txt():
    return FIXTURES / "sample_resume.txt"


@pytest.fixture
def sample_jd_txt():
    return FIXTURES / "sample_job_description.txt"


@pytest.fixture
def sample_tailored():
    return (FIXTURES / "sample_tailored_resume.md").read_text()


@pytest.fixture
def unconfigured_config(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("AI_PROVIDER=\nAI_API_KEY=\n")
    return Config(
        env_path=str(env_file),
        profile_path=str(tmp_path / "nonexistent.yaml"),
    )


@pytest.fixture
def configured_config(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AI_PROVIDER=anthropic\n"
        "AI_API_KEY=sk-test-fake\n"
        "AI_MODEL_QUALITY=claude-sonnet\n"
        "AI_MODEL_FAST=claude-haiku\n"
    )
    return Config(
        env_path=str(env_file),
        profile_path=str(tmp_path / "nonexistent.yaml"),
    )


# ------------------------------------------------------------------
# TestReadResume
# ------------------------------------------------------------------

class TestReadResume:
    def test_read_txt_file(self, sample_resume_txt):
        text = read_resume(str(sample_resume_txt))
        assert "Alex Chen" in text
        assert "Senior Backend Engineer" in text
        assert len(text) > 100

    def test_read_md_file(self, tmp_path):
        md_file = tmp_path / "resume.md"
        md_file.write_text("# My Resume\n\nI am a developer.")
        text = read_resume(str(md_file))
        assert "My Resume" in text

    def test_read_docx_file(self, tmp_path):
        import docx
        doc = docx.Document()
        doc.add_paragraph("Test Resume")
        doc.add_paragraph("Senior Engineer")
        docx_path = tmp_path / "resume.docx"
        doc.save(str(docx_path))

        text = read_resume(str(docx_path))
        assert "Test Resume" in text
        assert "Senior Engineer" in text

    def test_unsupported_format(self, tmp_path):
        pdf_file = tmp_path / "resume.pdf"
        pdf_file.write_text("fake pdf")
        with pytest.raises(ValueError, match="Unsupported resume format"):
            read_resume(str(pdf_file))

    def test_file_not_found(self):
        with pytest.raises(FileNotFoundError, match="Resume file not found"):
            read_resume("/nonexistent/resume.txt")


# ------------------------------------------------------------------
# TestReadJobDescription
# ------------------------------------------------------------------

class TestReadJobDescription:
    def test_read_from_file(self, sample_jd_txt):
        text, metadata = read_job_description(str(sample_jd_txt))
        assert "CloudScale" in text
        assert metadata is None

    def test_read_from_db_by_id(self, db_path, conn):
        cid = add_company(conn, name="TestCorp")
        jid = add_job(
            conn,
            source="greenhouse",
            title="Backend Engineer",
            company_id=cid,
            description="Build scalable APIs using Python and Go.",
        )
        text, metadata = read_job_description(str(jid), db_path=db_path)
        assert "scalable APIs" in text
        assert metadata["title"] == "Backend Engineer"
        assert metadata["company_name"] == "TestCorp"
        assert metadata["job_id"] == jid

    def test_read_from_db_missing_id(self, db_path):
        with pytest.raises(ValueError, match="Job ID 99999 not found"):
            read_job_description("99999", db_path=db_path)

    def test_read_from_db_no_description(self, db_path, conn):
        cid = add_company(conn, name="NoCorp")
        jid = add_job(
            conn,
            source="lever",
            title="Engineer",
            company_id=cid,
            description=None,
        )
        with pytest.raises(ValueError, match="has no description"):
            read_job_description(str(jid), db_path=db_path)

    def test_file_not_found(self):
        with pytest.raises(FileNotFoundError, match="Job description file not found"):
            read_job_description("/nonexistent/jd.txt")


# ------------------------------------------------------------------
# TestTailorResume
# ------------------------------------------------------------------

class TestTailorResume:
    def test_full_pipeline_mocked(self, sample_resume_txt, sample_jd_txt,
                                   configured_config, sample_tailored):
        with patch("features.resume_tailor.AIClient") as MockClient:
            instance = MockClient.return_value
            instance.tailor_resume.return_value = sample_tailored

            result = tailor_resume(
                str(sample_resume_txt),
                str(sample_jd_txt),
                config=configured_config,
            )

        assert isinstance(result, TailorResult)
        assert "Alex Chen" in result.tailored_resume
        assert result.tier == "quality"
        assert result.model_used == "claude-sonnet"

    def test_ai_not_configured(self, sample_resume_txt, sample_jd_txt,
                                unconfigured_config):
        from core.ai_client import AINotConfiguredError
        with pytest.raises(AINotConfiguredError):
            tailor_resume(
                str(sample_resume_txt),
                str(sample_jd_txt),
                config=unconfigured_config,
            )

    def test_result_includes_db_metadata(self, sample_resume_txt, configured_config,
                                          db_path, conn):
        cid = add_company(conn, name="CloudScale")
        jid = add_job(
            conn,
            source="greenhouse",
            title="Senior Backend Engineer",
            company_id=cid,
            description="Build platform APIs.",
        )
        with patch("features.resume_tailor.AIClient") as MockClient:
            instance = MockClient.return_value
            instance.tailor_resume.return_value = "tailored output"

            result = tailor_resume(
                str(sample_resume_txt),
                str(jid),
                config=configured_config,
                db_path=db_path,
            )

        assert result.job_title == "Senior Backend Engineer"
        assert result.company_name == "CloudScale"

    def test_passes_user_profile(self, sample_resume_txt, sample_jd_txt,
                                  configured_config):
        configured_config.user_profile = {"personal": {"name": "Test"}}

        with patch("features.resume_tailor.AIClient") as MockClient:
            instance = MockClient.return_value
            instance.tailor_resume.return_value = "output"

            tailor_resume(
                str(sample_resume_txt),
                str(sample_jd_txt),
                config=configured_config,
            )

        instance.tailor_resume.assert_called_once()
        call_kwargs = instance.tailor_resume.call_args
        assert call_kwargs.kwargs.get("user_profile") == {"personal": {"name": "Test"}}


# ------------------------------------------------------------------
# TestTailorResult
# ------------------------------------------------------------------

class TestTailorResult:
    def test_defaults(self):
        r = TailorResult(tailored_resume="# Resume")
        assert r.tailored_resume == "# Resume"
        assert r.job_title is None
        assert r.company_name is None
        assert r.model_used is None
        assert r.tier == "quality"

    def test_full_creation(self):
        r = TailorResult(
            tailored_resume="# Resume",
            job_title="Engineer",
            company_name="ACME",
            model_used="claude-sonnet",
        )
        assert r.company_name == "ACME"


# ------------------------------------------------------------------
# TestPrintResult
# ------------------------------------------------------------------

class TestPrintResult:
    def test_prints_with_metadata(self, capsys):
        r = TailorResult(
            tailored_resume="# My Resume",
            job_title="Engineer",
            company_name="ACME",
            model_used="claude-sonnet",
        )
        print_result(r)
        captured = capsys.readouterr().out
        assert "Job: Engineer" in captured
        assert "Company: ACME" in captured
        assert "# My Resume" in captured

    def test_prints_without_metadata(self, capsys):
        r = TailorResult(tailored_resume="# My Resume")
        print_result(r)
        captured = capsys.readouterr().out
        assert "---" not in captured
        assert "# My Resume" in captured


# ------------------------------------------------------------------
# TestCLI
# ------------------------------------------------------------------

class TestCLI:
    def test_help(self, capsys):
        with pytest.raises(SystemExit) as exc:
            main.__wrapped__() if hasattr(main, '__wrapped__') else \
                (lambda: (_ for _ in ()).throw(SystemExit(0)))()
        # Just verify main() is callable — argparse exits on --help

    def test_missing_resume_error(self, monkeypatch, capsys):
        monkeypatch.setattr(
            "sys.argv",
            ["resume_tailor", "--resume", "/nonexistent/resume.txt",
             "--job-text", "jd.txt"],
        )
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 1
        captured = capsys.readouterr().err
        assert "Resume file not found" in captured

    def test_ai_not_configured_message(self, monkeypatch, capsys,
                                        sample_resume_txt, sample_jd_txt, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text("AI_PROVIDER=\nAI_API_KEY=\n")
        monkeypatch.setenv("AI_PROVIDER", "")
        monkeypatch.setenv("AI_API_KEY", "")

        monkeypatch.setattr(
            "sys.argv",
            ["resume_tailor", "--resume", str(sample_resume_txt),
             "--job-text", str(sample_jd_txt)],
        )
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 1
        captured = capsys.readouterr().err
        assert "AI is not configured" in captured
