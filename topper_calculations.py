
import mysql.connector
from config import Config

def get_connection():
    return mysql.connector.connect(
        host=Config.DB_HOST,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME
    )

def semester_toppers():
    db = get_connection()
    cursor = db.cursor(dictionary=True)

    query = """
    SELECT
        sem.semester_code,
        st.branch,
        st.regdno,
        st.student_name,
        sr.sgpa
    FROM semester_results sr
    JOIN students st
        ON sr.student_id = st.student_id
    JOIN semesters sem
        ON sr.semester_id = sem.semester_id
    WHERE sr.sgpa = (
        SELECT MAX(sr2.sgpa)
        FROM semester_results sr2
        WHERE sr2.semester_id = sr.semester_id
    )
    ORDER BY sem.semester_id;
    """

    cursor.execute(query)
    results = cursor.fetchall()

    print("\n========== SEMESTER TOPPERS ==========")

    for row in results:
        print(
            row["semester_code"],
            row["branch"],
            row["regdno"],
            row["student_name"],
            row["sgpa"]
        )

    cursor.close()
    db.close()


if __name__ == "__main__":
    semester_toppers()
