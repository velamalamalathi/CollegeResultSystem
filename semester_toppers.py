
import mysql.connector

conn = mysql.connector.connect(
    host="localhost",
    user="root",
    password="Krishna@29#",
    database="college_result_db"
)

cursor = conn.cursor()

query = """
SELECT
    sem.semester_code,
    s.branch,
    s.regdno,
    s.student_name,
    sr.sgpa
FROM semester_results sr
JOIN students s
    ON sr.student_id = s.student_id
JOIN semesters sem
    ON sr.semester_id = sem.semester_id
WHERE sr.sgpa IS NOT NULL
AND sr.sgpa = (
    SELECT MAX(sr2.sgpa)
    FROM semester_results sr2
    WHERE sr2.semester_id = sr.semester_id
)
ORDER BY sem.semester_id, s.branch, s.regdno
"""

cursor.execute(query)

print("\n========== SEMESTER-WISE TOPPERS ==========\n")

for row in cursor.fetchall():
    print(
        f"Semester: {row[0]} | "
        f"Branch: {row[1]} | "
        f"Reg No: {row[2]} | "
        f"Name: {row[3]} | "
        f"SGPA: {row[4]}"
    )

cursor.close()
conn.close()
