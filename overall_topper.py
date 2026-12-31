
import mysql.connector
from config import Config

def get_connection():
    return mysql.connector.connect(
        host=Config.DB_HOST,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME
    )

def overall_college_topper():
    db = get_connection()
    cursor = db.cursor(dictionary=True)

    query = """
    SELECT
        st.regdno,
        st.student_name,
        st.branch,
        COUNT(sr.sgpa) AS semesters_completed,
        ROUND(AVG(sr.sgpa), 3) AS average_sgpa
    FROM students st
    JOIN semester_results sr
        ON st.student_id = sr.student_id
    WHERE sr.sgpa IS NOT NULL
    GROUP BY
        st.student_id,
        st.regdno,
        st.student_name,
        st.branch
    HAVING COUNT(sr.sgpa) = 6
    ORDER BY average_sgpa DESC;
    """

    cursor.execute(query)
    results = cursor.fetchall()

    print("\n========== OVERALL COLLEGE TOPPER ==========")

    if not results:
        print("No eligible students found.")
    else:
        highest = results[0]["average_sgpa"]

        for rank, student in enumerate(results, start=1):
            if student["average_sgpa"] != highest:
                break

            print("\nRank:", rank)
            print("Register Number:", student["regdno"])
            print("Student Name:", student["student_name"])
            print("Branch:", student["branch"])
            print("Semesters:", student["semesters_completed"])
            print("Average SGPA:", student["average_sgpa"])

    cursor.close()
    db.close()


if __name__ == "__main__":
    overall_college_topper()
