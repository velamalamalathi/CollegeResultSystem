
import mysql.connector
from config import Config

def get_connection():
    return mysql.connector.connect(
        host=Config.DB_HOST,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME
    )

def section_toppers():
    db = get_connection()
    cursor = db.cursor(dictionary=True)

    query = """
    SELECT
        sem.semester_code,
        st.branch,
        st.section_name,
        st.regdno,
        st.student_name,
        sr.sgpa
    FROM semester_results sr
    JOIN students st
        ON sr.student_id = st.student_id
    JOIN semesters sem
        ON sr.semester_id = sem.semester_id
    WHERE sr.sgpa IS NOT NULL
      AND st.section_name IS NOT NULL
      AND TRIM(st.section_name) != ''
      AND sr.sgpa = (
          SELECT MAX(sr2.sgpa)
          FROM semester_results sr2
          JOIN students st2
              ON sr2.student_id = st2.student_id
          WHERE sr2.semester_id = sr.semester_id
            AND st2.branch = st.branch
            AND st2.section_name = st.section_name
      )
    ORDER BY sem.semester_id, st.branch, st.section_name;
    """

    cursor.execute(query)
    results = cursor.fetchall()

    print("\n========== SECTION-WISE TOPPERS ==========")

    for row in results:
        print(
            row["semester_code"],
            row["branch"],
            row["section_name"],
            row["regdno"],
            row["student_name"],
            row["sgpa"]
        )

    print("\nTotal topper records:", len(results))

    cursor.close()
    db.close()


if __name__ == "__main__":
    section_toppers()
