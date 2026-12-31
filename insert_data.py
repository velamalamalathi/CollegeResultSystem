
import pandas as pd
import mysql.connector
from pathlib import Path
from config import Config

# 1. Load cleaned CSV
CSV_FILE = Path("datasets/combined_college_results.csv")

df = pd.read_csv(CSV_FILE, encoding="utf-8-sig")
df.columns = df.columns.str.strip().str.lower()

print("CSV loaded:", len(df), "records")

# 2. Check required columns
required = ["regdno", "name", "fname", "branch_code", "semester", "sgpa"]
missing = [col for col in required if col not in df.columns]

if missing:
    raise ValueError(f"Missing CSV columns: {missing}")

# 3. Connect to MySQL
conn = mysql.connector.connect(
    host=Config.DB_HOST,
    user=Config.DB_USER,
    password=Config.DB_PASSWORD,
    database=Config.DB_NAME
)

cursor = conn.cursor()

try:
    # 4. Insert unique students
    students = df[
        ["regdno", "name", "fname", "branch_code"]
    ].copy()

    students["regdno"] = students["regdno"].astype(str).str.strip()
    students = students.drop_duplicates(subset=["regdno"])

    student_sql = """
        INSERT IGNORE INTO students
        (regdno, student_name, father_name, branch)
        VALUES (%s, %s, %s, %s)
    """

    student_data = []

    for _, row in students.iterrows():
        student_data.append((
            row["regdno"],
            str(row["name"]).strip(),
            None if pd.isna(row["fname"]) else str(row["fname"]).strip(),
            None if pd.isna(row["branch_code"]) else str(row["branch_code"]).strip()
        ))

    cursor.executemany(student_sql, student_data)
    conn.commit()

    print("Unique student records processed:", len(student_data))

    # 5. Get student IDs
    cursor.execute("SELECT student_id, regdno FROM students")
    student_map = {
        regdno: student_id
        for student_id, regdno in cursor.fetchall()
    }

    # 6. Get semester IDs
    cursor.execute("SELECT semester_id, semester_code FROM semesters")
    semester_map = {
        code: semester_id
        for semester_id, code in cursor.fetchall()
    }

    # 7. Prepare semester results
    result_sql = """
        INSERT INTO semester_results
        (student_id, semester_id, sgpa, source_file)
        VALUES (%s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
        sgpa = VALUES(sgpa),
        source_file = VALUES(source_file)
    """

    results = []
    skipped = 0

    for _, row in df.iterrows():

        regdno = str(row["regdno"]).strip()
        semester = str(row["semester"]).strip()

        student_id = student_map.get(regdno)
        semester_id = semester_map.get(semester)

        if not student_id or not semester_id:
            skipped += 1
            continue

        sgpa = None if pd.isna(row["sgpa"]) else float(row["sgpa"])

        source = (
            str(row["source_file"])
            if "source_file" in df.columns and pd.notna(row["source_file"])
            else CSV_FILE.name
        )

        results.append((
            student_id,
            semester_id,
            sgpa,
            source
        ))

    cursor.executemany(result_sql, results)
    conn.commit()

    print("\n========== IMPORT SUMMARY ==========")
    print("Students in database:", len(student_map))
    print("Semester records processed:", len(results))
    print("Skipped records:", skipped)
    print("====================================")

except Exception:
    conn.rollback()
    raise

finally:
    cursor.close()
    conn.close()

print("\nDATABASE IMPORT COMPLETED!")
