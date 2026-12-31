"""Import subject-level result slots for VIDYAI analytics.

Default mode is DRY RUN. Use --apply only after reviewing the summary.
The script creates subject_results and upserts subject rows without deleting
or replacing students/semester_results. It assumes insert_data.py has already
loaded the matching students and semesters.
"""
from __future__ import annotations

import argparse
import math
import re
from pathlib import Path
from typing import Optional

import pandas as pd
import mysql.connector
from config import Config

BRANCH_CODES = ("AIT", "AEC", "AEE", "ACB", "ACS", "ACM", "ADS", "AME", "ACE")
DEFAULT_CSV = Path("datasets/combined_college_results.csv")

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS subject_results (
    subject_result_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    student_id INT NOT NULL,
    semester_id INT NOT NULL,
    subject_slot TINYINT UNSIGNED NOT NULL,
    external_marks DECIMAL(6,2) NULL,
    external_status VARCHAR(20) NULL,
    internal_marks DECIMAL(6,2) NULL,
    total_marks DECIMAL(6,2) NULL,
    credits DECIMAL(5,2) NOT NULL,
    grade_point DECIMAL(4,2) NOT NULL,
    result_status VARCHAR(20) NOT NULL,
    source_file VARCHAR(255) NULL,
    imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (subject_result_id),
    UNIQUE KEY uq_subject_student_sem_slot (student_id, semester_id, subject_slot),
    KEY idx_subject_semester (semester_id),
    KEY idx_subject_student (student_id),
    KEY idx_subject_status (result_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

UPSERT_SQL = """
INSERT INTO subject_results
(student_id, semester_id, subject_slot, external_marks, external_status,
 internal_marks, total_marks, credits, grade_point, result_status, source_file)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
ON DUPLICATE KEY UPDATE
 external_marks=VALUES(external_marks),
 external_status=VALUES(external_status),
 internal_marks=VALUES(internal_marks),
 total_marks=VALUES(total_marks),
 credits=VALUES(credits),
 grade_point=VALUES(grade_point),
 result_status=VALUES(result_status),
 source_file=VALUES(source_file)
"""


def numeric_or_none(value) -> Optional[float]:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text or text.upper() in {"NAN", "NONE", "NULL", "-"}:
        return None
    try:
        number = float(text)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def status_text(value) -> Optional[str]:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip().upper()
    if not text or text in {"NAN", "NONE", "NULL", "-"}:
        return None
    return text if numeric_or_none(value) is None else None


def infer_branch(regdno: str, branch_value) -> Optional[str]:
    candidate = str(branch_value).strip().upper() if branch_value is not None and not pd.isna(branch_value) else ""
    if candidate in BRANCH_CODES:
        return candidate
    upper_reg = str(regdno or "").strip().upper()
    match = re.search(r"(" + "|".join(BRANCH_CODES) + r")", upper_reg)
    return match.group(1) if match else None


def resolve_csv(requested: Optional[str]) -> Path:
    if requested:
        path = Path(requested)
        if not path.exists():
            raise FileNotFoundError(f"CSV not found: {path}")
        return path
    candidates = [
        DEFAULT_CSV,
        Path("datasets/combined_college_results_ready.csv"),
        Path("datasets/combined_college_results_ready(1).csv"),
    ]
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(
        "Could not find the combined results CSV. Copy it into datasets/ as "
        "combined_college_results.csv, or run with --csv <path>."
    )


def main():
    parser = argparse.ArgumentParser(description="Import subject-level result slots for VIDYAI")
    parser.add_argument("--csv", help="Path to the combined results CSV")
    parser.add_argument("--apply", action="store_true", help="Create/update subject_results in MySQL")
    parser.add_argument("--no-branch-backfill", action="store_true", help="Do not fill missing student branch codes from registration numbers")
    args = parser.parse_args()

    csv_path = resolve_csv(args.csv)
    df = pd.read_csv(csv_path, encoding="utf-8-sig", dtype=object)
    df.columns = df.columns.str.strip().str.lower()
    required = {"regdno", "semester", "branch_code"}
    required.update({f"{prefix}{slot}" for prefix in ("cr", "gp") for slot in range(1, 13)})
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(f"CSV is missing required columns: {missing}")

    print(f"CSV: {csv_path}")
    print(f"Rows: {len(df):,}")
    print("Rule: GP > 0 = PASS; GP = 0 = NOT_PASSED; only credits > 0 are counted.")

    conn = mysql.connector.connect(
    host=Config.DB_HOST,
    user=Config.DB_USER,
    password=Config.DB_PASSWORD,
    database=Config.DB_NAME
)
    
    cursor = conn.cursor()
    try:
        # Resolve existing student and semester IDs; this script does not create base student records.
        cursor.execute("SELECT student_id, regdno, branch FROM students")
        student_rows = cursor.fetchall()
        student_map = {str(reg).strip().upper(): (int(sid), branch) for sid, reg, branch in student_rows}
        cursor.execute("SELECT semester_id, semester_code FROM semesters")
        semester_map = {str(code).strip(): int(sid) for sid, code in cursor.fetchall()}

        prepared = []
        branch_updates = {}
        skipped_no_student = 0
        skipped_no_semester = 0
        skipped_credit = 0
        seen_key = set()
        for row in df.to_dict(orient="records"):
            regdno = str(row.get("regdno") or "").strip().upper()
            semester = str(row.get("semester") or "").strip()
            student_data = student_map.get(regdno)
            semester_id = semester_map.get(semester)
            if not student_data:
                skipped_no_student += 1
                continue
            if not semester_id:
                skipped_no_semester += 1
                continue
            student_id, current_branch = student_data
            inferred = infer_branch(regdno, row.get("branch_code"))
            if inferred and (current_branch is None or str(current_branch).strip().lower() in {"", "unknown", "none"}):
                branch_updates[student_id] = inferred

            source_file = str(row.get("source_file") or csv_path.name)[:255]
            for slot in range(1, 13):
                credits = numeric_or_none(row.get(f"cr{slot}"))
                if credits is None or credits <= 0:
                    skipped_credit += 1
                    continue
                gp = numeric_or_none(row.get(f"gp{slot}"))
                if gp is None:
                    raise ValueError(
                        f"Missing grade point for credit-bearing subject: {regdno}, {semester}, slot {slot}. "
                        "Resolve this row before importing so it is not counted incorrectly."
                    )
                key = (student_id, semester_id, slot)
                if key in seen_key:
                    raise ValueError(
                        f"Duplicate student/semester/subject slot found in CSV: {regdno}, {semester}, slot {slot}. "
                        "Check supplementary attempts before importing."
                    )
                seen_key.add(key)
                external_raw = row.get(f"e{slot}")
                prepared.append((
                    student_id,
                    semester_id,
                    slot,
                    numeric_or_none(external_raw),
                    status_text(external_raw),
                    numeric_or_none(row.get(f"i{slot}")),
                    numeric_or_none(row.get(f"t{slot}")),
                    credits,
                    gp,
                    "PASS" if gp > 0 else "NOT_PASSED",
                    source_file,
                ))

        passed = sum(1 for item in prepared if item[8] > 0)
        not_passed = len(prepared) - passed
        print("\n========== SUBJECT IMPORT CHECK ==========")
        print(f"Credit-bearing subject rows prepared: {len(prepared):,}")
        print(f"PASS rows (GP > 0): {passed:,}")
        print(f"NOT_PASSED rows (GP = 0): {not_passed:,}")
        print(f"Skipped zero/blank-credit slots: {skipped_credit:,}")
        print(f"Rows skipped (student not in DB): {skipped_no_student:,}")
        print(f"Rows skipped (semester not in DB): {skipped_no_semester:,}")
        print(f"Missing student department codes recoverable from registration number: {len(branch_updates):,}")
        print("==========================================")

        if not args.apply:
            print("\nDRY RUN ONLY — no MySQL rows or tables were changed.")
            print("Review the counts above. Re-run with --apply to import these subject records.")
            return

        cursor.execute(CREATE_TABLE_SQL)
        conn.commit()  # CREATE TABLE is DDL and commits in MySQL.
        conn.start_transaction()
        if prepared:
            cursor.executemany(UPSERT_SQL, prepared)
        if branch_updates and not args.no_branch_backfill:
            cursor.executemany(
                "UPDATE students SET branch=%s WHERE student_id=%s AND (branch IS NULL OR TRIM(branch)='' OR branch='Unknown')",
                [(branch, student_id) for student_id, branch in branch_updates.items()]
            )
        conn.commit()
        print("\nSUBJECT RESULTS IMPORT COMPLETED.")
        print(f"Upserted subject rows: {len(prepared):,}")
        print(f"Student branch codes backfilled: {0 if args.no_branch_backfill else len(branch_updates):,}")
        print("Existing students and semester_results rows were not deleted.")
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()
        
if __name__ == "__main__":
    main()
