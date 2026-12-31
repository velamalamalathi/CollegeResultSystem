
import os
import joblib
import mysql.connector
import pandas as pd

from config import Config


MODEL_PATH = os.path.join(
    "models", "sgpa_predictor.joblib"
)

SEMESTER_SEQUENCE = [
    "1-1", "1-2", "2-1",
    "2-2", "3-1", "3-2"
]


def get_connection():
    return mysql.connector.connect(
        host=Config.DB_HOST,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME
    )


def predict_next_sgpa(regdno):
    if not os.path.exists(MODEL_PATH):
        return {
            "success": False,
            "message": "Trained ML model was not found."
        }

    db = None
    cursor = None

    try:
        # Load the saved model
        bundle = joblib.load(MODEL_PATH)
        model = bundle["model"]
        features = bundle["features"]

        # Connect to database
        db = get_connection()
        cursor = db.cursor(dictionary=True)

        # Find student
        cursor.execute("""
            SELECT student_id, student_name, regdno, branch
            FROM students
            WHERE UPPER(regdno) = UPPER(%s)
            LIMIT 1
        """, (regdno.strip(),))

        student = cursor.fetchone()

        if not student:
            return {
                "success": False,
                "message": "Student registration number not found."
            }

        # Fetch available semester results
        cursor.execute("""
            SELECT sem.semester_code, sr.sgpa
            FROM semester_results sr
            JOIN semesters sem
                ON sem.semester_id = sr.semester_id
            WHERE sr.student_id = %s
              AND sr.sgpa IS NOT NULL
            ORDER BY sem.semester_id
        """, (student["student_id"],))

        results = cursor.fetchall()

        # Keep valid semester records
        result_map = {
            row["semester_code"]: float(row["sgpa"])
            for row in results
            if row["semester_code"] in SEMESTER_SEQUENCE
        }

        completed = [
            semester for semester in SEMESTER_SEQUENCE
            if semester in result_map
        ]

        if len(completed) < 2:
            return {
                "success": False,
                "message": "At least two semester SGPA results are required."
            }

        previous_semesters = completed[-2:]

        # Ensure the previous semesters are consecutive
        first_index = SEMESTER_SEQUENCE.index(
            previous_semesters[0]
        )
        second_index = SEMESTER_SEQUENCE.index(
            previous_semesters[1]
        )

        if second_index != first_index + 1:
            return {
                "success": False,
                "message": "Two consecutive semester results are required."
            }

        if second_index == len(SEMESTER_SEQUENCE) - 1:
            return {
                "success": False,
                "message": "No next semester is available in the current dataset."
            }

        previous_2 = result_map[previous_semesters[0]]
        previous_1 = result_map[previous_semesters[1]]

        next_semester = SEMESTER_SEQUENCE[second_index + 1]

        # Prepare model input
        input_data = pd.DataFrame([{
            "previous_2_sgpa": previous_2,
            "previous_1_sgpa": previous_1,
            "previous_average_sgpa": (
                previous_2 + previous_1
            ) / 2,
            "sgpa_change": previous_1 - previous_2
        }])

        input_data = input_data[features]

        prediction = float(model.predict(input_data)[0])

        # Keep prediction within SGPA range
        prediction = max(0.0, min(10.0, prediction))

        return {
            "success": True,
            "student_name": student["student_name"],
            "regdno": student["regdno"],
            "branch": student["branch"],
            "previous_semesters": previous_semesters,
            "previous_2_sgpa": previous_2,
            "previous_1_sgpa": previous_1,
            "predicted_semester": next_semester,
            "predicted_sgpa": round(prediction, 3),
            "note": (
                "Experimental ML estimate only. "
                "This is not an official university result."
            )
        }

    except Exception as error:
        print("SGPA prediction error:", error)

        return {
            "success": False,
            "message": "Prediction failed. Check the Flask terminal."
        }

    finally:
        if cursor is not None:
            cursor.close()

        if db is not None and db.is_connected():
            db.close()
