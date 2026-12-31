
from flask import Blueprint, render_template
import mysql.connector
from config import Config

main = Blueprint("main", __name__)

def get_connection():
    return mysql.connector.connect(
        host="localhost",
        user="root",
        password="Krishna@29#",
        database="college_result_db"
        
    )

@main.route("/")
def home():
    db = get_connection()
    cursor = db.cursor(dictionary=True)

    try:
        # Dashboard counts
        cursor.execute("SELECT COUNT(*) AS total FROM students")
        total_students = cursor.fetchone()["total"]

        cursor.execute("SELECT COUNT(*) AS total FROM semesters")
        total_semesters = cursor.fetchone()["total"]

        cursor.execute("SELECT COUNT(*) AS total FROM semester_results")
        total_results = cursor.fetchone()["total"]

        cursor.execute("""
            SELECT COUNT(DISTINCT branch) AS total
            FROM students
            WHERE branch IS NOT NULL AND branch != 'Unknown'
        """)
        total_branches = cursor.fetchone()["total"]

        # Semester-wise toppers (includes ties)
        cursor.execute("""
            SELECT
                sem.semester_code,
                sem.semester_name,
                st.student_name,
                st.regdno,
                st.branch,
                sr.sgpa
            FROM semester_results sr
            JOIN students st
                ON sr.student_id = st.student_id
            JOIN semesters sem
                ON sr.semester_id = sem.semester_id
            JOIN (
                SELECT semester_id, MAX(sgpa) AS highest_sgpa
                FROM semester_results
                WHERE sgpa IS NOT NULL
                GROUP BY semester_id
            ) tops
                ON sr.semester_id = tops.semester_id
                AND sr.sgpa = tops.highest_sgpa
            ORDER BY sem.semester_id, st.regdno
        """)

        semester_toppers = cursor.fetchall()
        
        # Branch-wise toppers (includes ties)
        cursor.execute("""
            SELECT
                sem.semester_code,
                st.branch,
                st.student_name,
                st.regdno,
                sr.sgpa
            FROM semester_results sr
            JOIN students st
                ON sr.student_id = st.student_id
            JOIN semesters sem
                ON sr.semester_id = sem.semester_id
            JOIN (
                SELECT
                    sr2.semester_id,
                    st2.branch,
                    MAX(sr2.sgpa) AS highest_sgpa
                FROM semester_results sr2
                JOIN students st2
                    ON sr2.student_id = st2.student_id
                WHERE sr2.sgpa IS NOT NULL
                  AND st2.branch IS NOT NULL
                  AND st2.branch != 'Unknown'
                GROUP BY sr2.semester_id, st2.branch
            ) tops
                ON sr.semester_id = tops.semester_id
                AND st.branch = tops.branch
                AND sr.sgpa = tops.highest_sgpa
            ORDER BY sem.semester_id, st.branch, st.regdno
        """)

        branch_toppers = cursor.fetchall()


        return render_template(
            "index.html",
            total_students=total_students,
            total_semesters=total_semesters,
            total_results=total_results,
            total_branches=total_branches,
            semester_toppers=semester_toppers
        )

    finally:
        cursor.close()
        db.close()
