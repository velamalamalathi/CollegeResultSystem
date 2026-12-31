"""
Prepare SGPA prediction examples from the project's MySQL database.
Only uses three consecutive, non-null semester SGPA records:
two previous semesters as features, the next semester as target.
"""
import pandas as pd
from pathlib import Path
import mysql.connector
from config import Config


def get_connection():
    return mysql.connector.connect(
        host=Config.DB_HOST,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME
    )

SEMESTER_ORDER = ["1-1", "1-2", "2-1", "2-2", "3-1", "3-2"]


def fetch_semester_results():
    db = get_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute("""
            SELECT st.student_id, st.regdno, st.branch,
                   sem.semester_code, sr.sgpa
            FROM students st
            JOIN semester_results sr ON sr.student_id = st.student_id
            JOIN semesters sem ON sem.semester_id = sr.semester_id
            WHERE sr.sgpa IS NOT NULL
              AND sem.semester_code IN
                  ('1-1', '1-2', '2-1', '2-2', '3-1', '3-2')
            ORDER BY st.student_id, sem.semester_id
        """)
        return cursor.fetchall()
    finally:
        cursor.close()
        db.close()


def build_training_dataset(rows):
    grouped = {}
    for row in rows:
        grouped.setdefault(row["student_id"], []).append(row)

    position = {code: i for i, code in enumerate(SEMESTER_ORDER)}
    records = []

    for student_id, student_rows in grouped.items():
        values = {}
        for row in student_rows:
            code = row["semester_code"]
            if code in position and row["sgpa"] is not None:
                values[code] = float(row["sgpa"])

        for i in range(2, len(SEMESTER_ORDER)):
            old_code, previous_code, target_code = SEMESTER_ORDER[i-2:i+1]
            if not all(code in values for code in
                       (old_code, previous_code, target_code)):
                continue

            old_sgpa = values[old_code]
            previous_sgpa = values[previous_code]
            records.append({
                "student_id": student_id,
                "regdno": student_rows[0]["regdno"],
                "branch": student_rows[0]["branch"],
                "previous_2_sgpa": old_sgpa,
                "previous_1_sgpa": previous_sgpa,
                "previous_average_sgpa": (old_sgpa + previous_sgpa) / 2,
                "sgpa_change": previous_sgpa - old_sgpa,
                "target_semester": target_code,
                "target_sgpa": values[target_code],
            })

    columns = [
        "student_id", "regdno", "branch", "previous_2_sgpa",
        "previous_1_sgpa", "previous_average_sgpa", "sgpa_change",
        "target_semester", "target_sgpa"
    ]
    return pd.DataFrame(records, columns=columns)


def prepare_dataset(output_path="datasets/ml_sgpa_training_data.csv"):
    rows = fetch_semester_results()
    dataset = build_training_dataset(rows)
    if dataset.empty:
        raise ValueError(
            "No training examples found. Check consecutive semester SGPA data."
        )

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    dataset.to_csv(destination, index=False)

    print(f"Database result rows read: {len(rows)}")
    print(f"Training examples created: {len(dataset)}")
    print(f"Unique students: {dataset['student_id'].nunique()}")
    print(f"Saved dataset: {destination.resolve()}")
    print("\nExamples by target semester:")
    print(dataset["target_semester"].value_counts().sort_index().to_string())
    print("\nFirst 10 examples:")
    print(dataset.head(10).to_string(index=False))
    return dataset


if __name__ == "__main__":
    prepare_dataset()
