"""
Resume tailoring module — library-first design with CLI wrapper.

Usage:
    python -m features.resume_tailor --resume resume.docx --job-id 42
    python -m features.resume_tailor --resume resume.docx --job-text jd.txt
    python -m features.resume_tailor --resume resume.txt --job-text - < jd.txt
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from core.ai_client import AIClient, AINotConfiguredError, AICallError
from core.config import Config
from core.logger import get_logger

logger = get_logger(__name__)


# ------------------------------------------------------------------
# Data classes
# ------------------------------------------------------------------

@dataclass
class TailorResult:
    """Result of a resume tailoring operation."""
    tailored_resume: str
    job_title: str | None = None
    company_name: str | None = None
    model_used: str | None = None
    tier: str = "quality"


# ------------------------------------------------------------------
# Library functions
# ------------------------------------------------------------------

def read_resume(path: str) -> str:
    """Read a resume file and return its text content.

    Supports .docx, .txt, and .md formats.

    Raises:
        FileNotFoundError: If the file does not exist.
        ValueError: If the file format is not supported.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Resume file not found: {path}")

    suffix = p.suffix.lower()
    if suffix == ".docx":
        try:
            import docx
        except ImportError:
            raise ValueError("python-docx not installed. Run: pip install python-docx")
        doc = docx.Document(str(p))
        paragraphs = [para.text for para in doc.paragraphs if para.text.strip()]
        return "\n".join(paragraphs)
    elif suffix in (".txt", ".md"):
        return p.read_text(encoding="utf-8")
    else:
        raise ValueError(
            f"Unsupported resume format: '{suffix}'. Use .docx, .txt, or .md"
        )


def read_job_description(
    source: str, db_path: str | None = None
) -> tuple[str, dict | None]:
    """Read a job description from a file, stdin, or database.

    Args:
        source: A file path, "-" for stdin, or a numeric job ID.
        db_path: Optional database path (for job ID lookups).

    Returns:
        Tuple of (job_description_text, job_metadata_dict_or_None).

    Raises:
        FileNotFoundError: If a file path is given but doesn't exist.
        ValueError: If a job ID is given but not found or has no description.
    """
    # Stdin
    if source == "-":
        text = sys.stdin.read()
        if not text.strip():
            raise ValueError("No job description provided on stdin")
        return text, None

    # Job ID from database
    if source.isdigit():
        from core.db import get_connection, init_db
        init_db(db_path)
        conn = get_connection(db_path)
        try:
            row = conn.execute(
                """SELECT j.*, c.name as company_name
                   FROM jobs j LEFT JOIN companies c ON j.company_id = c.id
                   WHERE j.id = ?""",
                (int(source),),
            ).fetchone()
            if not row:
                raise ValueError(f"Job ID {source} not found in database")
            description = row["description"]
            if not description or not description.strip():
                title = row["title"] or "unknown"
                raise ValueError(
                    f"Job ID {source} ({title}) has no description"
                )
            metadata = {
                "job_id": row["id"],
                "title": row["title"],
                "company_name": row["company_name"],
                "location": row["location"],
                "job_url": row["job_url"],
            }
            return description, metadata
        finally:
            conn.close()

    # File path
    p = Path(source)
    if not p.exists():
        raise FileNotFoundError(f"Job description file not found: {source}")
    return p.read_text(encoding="utf-8"), None


def tailor_resume(
    resume_path: str,
    job_source: str,
    config: Config | None = None,
    db_path: str | None = None,
) -> TailorResult:
    """Tailor a resume for a job description — full pipeline.

    Args:
        resume_path: Path to the master resume file (.docx, .txt, .md).
        job_source: Job description source (file path, "-" for stdin, or job ID).
        config: Optional Config instance (loaded from defaults if None).
        db_path: Optional database path for job ID lookups.

    Returns:
        TailorResult with the tailored resume and metadata.

    Raises:
        AINotConfiguredError: If AI is not configured.
        AICallError: If the AI provider call fails.
        FileNotFoundError: If resume or JD file not found.
        ValueError: If inputs are invalid.
    """
    if config is None:
        config = Config()

    resume_text = read_resume(resume_path)
    jd_text, job_metadata = read_job_description(job_source, db_path=db_path)

    client = AIClient(config, db_path=db_path)
    model_used = config.get_model("quality")

    tailored = client.tailor_resume(
        master_resume=resume_text,
        job_description=jd_text,
        user_profile=config.user_profile,
    )

    return TailorResult(
        tailored_resume=tailored,
        job_title=job_metadata.get("title") if job_metadata else None,
        company_name=job_metadata.get("company_name") if job_metadata else None,
        model_used=model_used,
    )


def print_result(result: TailorResult, file=None) -> None:
    """Print the tailored resume with optional metadata header."""
    if file is None:
        file = sys.stdout
    header_parts = []
    if result.job_title:
        header_parts.append(f"Job: {result.job_title}")
    if result.company_name:
        header_parts.append(f"Company: {result.company_name}")
    if result.model_used:
        header_parts.append(f"Model: {result.model_used}")

    if header_parts:
        print("---", file=file)
        for part in header_parts:
            print(part, file=file)
        print("---\n", file=file)

    print(result.tailored_resume, file=file)


# ------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Tailor a resume for a specific job description using AI",
    )
    parser.add_argument(
        "--resume", required=True,
        help="Path to master resume file (.docx, .txt, or .md)",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--job-id", help="Job ID from the database",
    )
    group.add_argument(
        "--job-text",
        help="Path to job description text file (use '-' for stdin)",
    )
    parser.add_argument(
        "--output", help="Path to write output file (default: stdout)",
    )
    parser.add_argument(
        "--no-profile", action="store_true",
        help="Skip user_profile.yaml context in the prompt",
    )
    args = parser.parse_args()

    try:
        config = Config()
        if args.no_profile:
            config.user_profile = None

        job_source = args.job_id if args.job_id else args.job_text
        result = tailor_resume(args.resume, job_source, config=config)

        if args.output:
            with open(args.output, "w", encoding="utf-8") as f:
                print_result(result, file=f)
            print(f"Tailored resume written to {args.output}")
        else:
            print_result(result)

    except AINotConfiguredError:
        print(
            "ERROR: AI is not configured. Set AI_PROVIDER and AI_API_KEY in .env\n"
            "See .env.example for configuration options.",
            file=sys.stderr,
        )
        sys.exit(1)
    except AICallError as e:
        print(f"ERROR: AI call failed: {e}", file=sys.stderr)
        sys.exit(1)
    except FileNotFoundError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
