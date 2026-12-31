"""
Import the VIDYAI subject catalogue into a dedicated MySQL table.

Default mode is DRY RUN: validates the CSV and checks table counts only.
Use --apply only after reviewing the dry-run report.

IMPORTANT:
- This script creates/updates ONLY `subject_catalogue`.
- It does NOT modify `students`, `semesters`, `semester_results`, or `subject_results`.
- `subject_slot` stays NULL until the CR/GP slot mapping is verified.
- Re-importing this catalogue updates descriptive fields but preserves any
  subject_slot/slot_mapping_verified values already set by a later mapping step.
"""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter
from pathlib import Path

import mysql.connector
from config import Config

ALLOWED_BRANCHES = {"AIT", "AEC", "AEE", "ACB", "ACS", "ACM", "ADS", "AME", "ACE"}
DEFAULT_CSV = Path("datasets/VIDYAI_All_Departments_Subject_Master_DRAFT.csv")

# Header aliases make the importer work with both the combined Title Case CSV
# and the original per-department snake_case draft CSVs.
HEADER_ALIASES = {
    "branch_code": {"branchcode", "departmentcode", "branch"},
    "branch_name": {"branchname", "departmentname", "department"},
    "semester": {"semester", "semestercode", "sem"},
    "sequence": {"sequenceinsyllabus", "sequence", "subjectsequence", "syllabusorder"},
    "subject_code": {"subjectcode", "coursecode", "code"},
    "subject_name": {"subjectname", "coursename", "title", "name"},
    "subject_type": {"subjecttype", "coursetype", "type"},
    "slot_mapping_status": {"slotmappingstatus", "mappingstatus"},
    "transcription_notes": {"transcriptionnotes", "notes"},
    "catalogue_completeness": {"cataloguecompleteness", "completeness", "status"},
}

BRANCH_NAMES = {
    "AIT": "Information Technology",
    "AEC": "Electronics and Communication Engineering",
    "AEE": "Electrical and Electronics Engineering",
    "ACB": "Cyber Security",
    "ACS": "Computer Science Engineering",
    "ACM": "Artificial Intelligence and Machine Learning",
    "ADS": "Data Science",
    "AME": "Mechanical Engineering",
    "ACE": "Civil Engineering",
}

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS subject_catalogue (
    subject_catalogue_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    branch_code VARCHAR(10) NOT NULL,
    branch_name VARCHAR(120) NOT NULL,
    semester_code VARCHAR(10) NOT NULL,
    sequence_in_syllabus SMALLINT UNSIGNED NOT NULL,
    subject_code VARCHAR(60) NOT NULL,
    subject_name VARCHAR(255) NOT NULL,
    subject_type VARCHAR(40) NULL,
    subject_slot TINYINT UNSIGNED NULL,
    slot_mapping_verified TINYINT(1) NOT NULL DEFAULT 0,
    slot_mapping_note VARCHAR(255) NULL,
    transcription_notes TEXT NULL,
    catalogue_completeness VARCHAR(120) NOT NULL DEFAULT 'Draft',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (subject_catalogue_id),
    UNIQUE KEY uq_catalogue_branch_sem_sequence
        (branch_code, semester_code, sequence_in_syllabus),
    KEY idx_catalogue_branch_semester (branch_code, semester_code),
    KEY idx_catalogue_subject_code (subject_code),
    CONSTRAINT chk_catalogue_subject_slot
        CHECK (subject_slot IS NULL OR subject_slot BETWEEN 1 AND 12)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

UPSERT_SQL = """
INSERT INTO subject_catalogue
(
    branch_code, branch_name, semester_code, sequence_in_syllabus,
    subject_code, subject_name, subject_type, slot_mapping_note,
    transcription_notes, catalogue_completeness
)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
ON DUPLICATE KEY UPDATE
    branch_name = VALUES(branch_name),
    subject_code = VALUES(subject_code),
    subject_name = VALUES(subject_name),
    subject_type = VALUES(subject_type),
    slot_mapping_note = VALUES(slot_mapping_note),
    transcription_notes = VALUES(transcription_notes),
    catalogue_completeness = VALUES(catalogue_completeness)
"""


def _normalise_header(value: str) -> str:
    """Make 'Branch Code', 'branch_code' and 'BRANCH-CODE' equivalent."""
    return re.sub(r"[^a-z0-9]", "", (value or "").replace("\ufeff", "").strip().lower())


def load_catalogue(path: Path):
    if not path.exists():
        raise FileNotFoundError(
            f"CSV not found: {path}. Put the combined CSV in datasets/ or use --csv <path>."
        )

    # Detect comma, semicolon or tab delimiters; default to comma.
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        sample = handle.read(8192)
        handle.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel

        reader = csv.DictReader(handle, dialect=dialect)
        actual_headers = reader.fieldnames or []
        header_lookup = {_normalise_header(h): h for h in actual_headers if h}

        column_map = {}
        missing = []
        # These five fields are essential. Other fields can be derived or defaulted.
        for canonical, aliases in HEADER_ALIASES.items():
            found = next(
                (header_lookup[a] for a in aliases if a in header_lookup),
                None
            )
            column_map[canonical] = found

        for required in ("branch_code", "semester", "sequence", "subject_code", "subject_name"):
            if not column_map[required]:
                missing.append(required)

        print("Detected CSV columns:", actual_headers)
        if missing:
            raise ValueError(
                "Could not identify required CSV fields: "
                f"{missing}. Headers detected: {actual_headers}. "
                "Use the combined subject master CSV, not the marks/results CSV."
            )

        rows = []
        branch_counts = Counter()
        seen = set()

        for line_number, raw in enumerate(reader, start=2):
            def value(field: str, default: str = "") -> str:
                actual = column_map.get(field)
                if not actual:
                    return default
                raw_value = raw.get(actual)
                return str(raw_value).strip() if raw_value is not None else default

            branch = value("branch_code").upper()
            branch_name = value("branch_name") or BRANCH_NAMES.get(branch, branch)
            semester = value("semester")
            sequence_raw = value("sequence")
            subject_code = value("subject_code")
            subject_name = value("subject_name")
            subject_type = value("subject_type") or None

            if branch not in ALLOWED_BRANCHES:
                raise ValueError(
                    f"Invalid or missing branch code on CSV line {line_number}: {branch!r}"
                )
            if semester not in {"1-1", "1-2", "2-1", "2-2", "3-1", "3-2"}:
                raise ValueError(
                    f"Invalid semester on CSV line {line_number}: {semester!r}"
                )
            try:
                sequence = int(sequence_raw)
            except (TypeError, ValueError):
                raise ValueError(
                    f"Sequence must be an integer on CSV line {line_number}: {sequence_raw!r}"
                )
            if sequence < 1:
                raise ValueError(f"Invalid sequence on CSV line {line_number}")
            if not subject_code or not subject_name:
                raise ValueError(
                    f"Missing subject code/name on CSV line {line_number}"
                )

            key = (branch, semester, sequence)
            if key in seen:
                raise ValueError(
                    f"Duplicate branch/semester/sequence {key} on CSV line {line_number}"
                )
            seen.add(key)
            branch_counts[branch] += 1

            rows.append((
                branch,
                branch_name,
                semester,
                sequence,
                subject_code,
                subject_name,
                subject_type,
                value("slot_mapping_status")[:255] or None,
                value("transcription_notes") or None,
                value("catalogue_completeness") or "Draft",
            ))

    return rows, branch_counts


def main():
    parser = argparse.ArgumentParser(
        description="Load VIDYAI subject names into subject_catalogue."
    )
    parser.add_argument("--csv", default=str(DEFAULT_CSV), help="Path to combined catalogue CSV.")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Create/update subject_catalogue in MySQL. Without this flag, runs dry-run only.",
    )
    args = parser.parse_args()

    csv_file = Path(args.csv)
    rows, branch_counts = load_catalogue(csv_file)

    print(f"CSV: {csv_file}")
    print(f"Subject catalogue rows validated: {len(rows):,}")
    if len(rows) != 495:
        print("NOTE: This is not the current 495-row combined master; check whether you copied the correct CSV.")
    print("Rows by department:")
    for branch in sorted(branch_counts):
        print(f"  {branch}: {branch_counts[branch]}")
    print("Subject-slot mapping: NOT assigned (subject_slot remains NULL).")
    print("No CR/GP marks or existing result tables will be changed.")

    conn = mysql.connector.connect(
        host=Config.DB_HOST,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME,
    )
    cursor = conn.cursor()
    try:
        cursor.execute("SHOW TABLES LIKE 'subject_catalogue'")
        table_exists = cursor.fetchone() is not None
        print(f"subject_catalogue table already exists: {table_exists}")

        if table_exists:
            cursor.execute("SELECT COUNT(*) FROM subject_catalogue")
            print(f"Existing subject_catalogue rows: {cursor.fetchone()[0]:,}")

        if not args.apply:
            print("\\nDRY RUN ONLY — no database changes were made.")
            print("Review the counts, then rerun with --apply to load the catalogue.")
            return

        cursor.execute(CREATE_TABLE_SQL)
        conn.commit()  # MySQL DDL commits implicitly.
        conn.start_transaction()
        if rows:
            cursor.executemany(UPSERT_SQL, rows)
        conn.commit()

        cursor.execute("SELECT COUNT(*) FROM subject_catalogue")
        total = cursor.fetchone()[0]
        print("\\nSUBJECT CATALOGUE IMPORT COMPLETED.")
        print(f"Rows in subject_catalogue after import: {total:,}")
        print("subject_slot is still NULL pending the CR/GP slot-mapping stage.")
        print("Existing student, semester, SGPA and subject result records were not modified.")

    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    main()
