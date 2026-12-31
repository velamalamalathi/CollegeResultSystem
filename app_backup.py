from openai import OpenAI
from flask import Flask, render_template, request, redirect, url_for, send_file, abort
import mysql.connector
import os
import json
from dotenv import load_dotenv
from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from config import Config
from ml_predictor import predict_next_sgpa

app = Flask(__name__)

# Load API credentials from the .env file beside app.py (independent of terminal folder)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(dotenv_path=os.path.join(BASE_DIR, ".env"), override=True)


# DEPARTMENT CODE AND FULL NAME MAPPING
DEPARTMENTS = {
    "AIT": "Information Technology",
    "AEC": "Electronics and Communication Engineering",
    "AEE": "Electrical and Electronics Engineering",
    "ACB": "Cyber Security",
    "ACS": "Computer Science Engineering",
    "ACM": "Artificial Intelligence and Machine Learning",
    "ADS": "Data Science",
    "AME": "Mechanical Engineering",
    "ACE": "Civil Engineering"
}



# DATABASE CONNECTION
def get_connection():
    return mysql.connector.connect(
        host=Config.DB_HOST,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME
    )


# COMMON RANKING FUNCTION
def get_student_rankings(cursor, branch=None):

    query = """
        SELECT
            ranked.*,
            RANK() OVER (
                ORDER BY ranked.average_sgpa DESC
            ) AS student_rank

        FROM (
            SELECT
                st.student_id,
                st.student_name,
                st.regdno,
                st.branch,

                CASE
                    WHEN st.regdno LIKE 'L24%'
                    THEN 'L24 - Lateral Entry'
                    ELSE 'R23 - Regular'
                END AS admission_type,

                COUNT(DISTINCT sr.semester_id)
                    AS completed_semesters,

                ROUND(AVG(sr.sgpa), 3)
                    AS average_sgpa

            FROM students st

            JOIN semester_results sr
                ON st.student_id = sr.student_id

            JOIN semesters sem
                ON sr.semester_id = sem.semester_id

            WHERE sr.sgpa IS NOT NULL

              AND (
                    (
                        st.regdno LIKE 'L24%'
                        AND sem.semester_code IN
                        ('2-1', '2-2', '3-1', '3-2')
                    )
                    OR
                    (
                        st.regdno NOT LIKE 'L24%'
                        AND sem.semester_code IN
                        ('1-1', '1-2', '2-1', '2-2', '3-1', '3-2')
                    )
              )
    """

    params = []

    if branch:
        query += " AND st.branch = %s "
        params.append(branch)

    query += """
            GROUP BY
                st.student_id,
                st.student_name,
                st.regdno,
                st.branch

            HAVING
                (
                    st.regdno LIKE 'L24%'
                    AND COUNT(DISTINCT sr.semester_id) = 4
                )
                OR
                (
                    st.regdno NOT LIKE 'L24%'
                    AND COUNT(DISTINCT sr.semester_id) = 6
                )

        ) AS ranked

        ORDER BY
            student_rank,
            ranked.regdno
    """

    cursor.execute(query, params)
    return cursor.fetchall()


# MAIN DASHBOARD AND ANALYSIS
@app.route("/", methods=["GET", "POST"])
def dashboard():

    view = request.args.get("view", "dashboard")
    branch = request.args.get("branch", "").strip()
    semester = request.args.get("semester", "").strip()

    # SGPA prediction form is handled inside the existing dashboard route.
    prediction = None
    prediction_error = None
    regdno = ""

    if view == "sgpa_prediction" and request.method == "POST":
        regdno = request.form.get("regdno", "").strip()
        if not regdno:
            prediction_error = "Please enter a registration number."
        else:
            result = predict_next_sgpa(regdno)
            if result.get("success"):
                prediction = result
            else:
                prediction_error = result.get(
                    "message", "Unable to generate prediction."
                )

    db = get_connection()
    cursor = db.cursor(dictionary=True)

    try:

        # 1. DASHBOARD COUNTS
        cursor.execute("SELECT COUNT(*) AS total FROM students")
        total_students = cursor.fetchone()["total"]

        cursor.execute("SELECT COUNT(*) AS total FROM semesters")
        total_semesters = cursor.fetchone()["total"]

        cursor.execute("SELECT COUNT(*) AS total FROM semester_results")
        total_results = cursor.fetchone()["total"]

        cursor.execute("""
            SELECT COUNT(DISTINCT branch) AS total
            FROM students
            WHERE branch IS NOT NULL
              AND branch != 'Unknown'
        """)
        total_branches = cursor.fetchone()["total"]


        # 2. GET DEPARTMENTS
        cursor.execute("""
            SELECT DISTINCT branch
            FROM students
            WHERE branch IS NOT NULL
              AND branch != 'Unknown'
            ORDER BY branch
        """)
        departments = cursor.fetchall()


        # 3. GET SEMESTERS
        cursor.execute("""
            SELECT semester_id, semester_code
            FROM semesters
            ORDER BY semester_id
        """)
        semesters = cursor.fetchall()


        # 4. INITIALIZE RESULT LISTS
        semester_toppers = []
        branch_toppers = []
        overall_toppers = []
        branch_rankings = []


        # 5. SEMESTER-WISE TOPPERS: HIGHEST SGPA ACROSS THE WHOLE COLLEGE
        if view == "semester_toppers" and semester:

            cursor.execute("""
                SELECT
                    sem.semester_code,
                    st.student_name,
                    st.regdno,
                    st.branch,
                    sr.sgpa
                FROM semester_results sr
                JOIN students st
                    ON sr.student_id = st.student_id
                JOIN semesters sem
                    ON sr.semester_id = sem.semester_id
                WHERE sr.semester_id = %s
                  AND sr.sgpa IS NOT NULL
                  AND sr.sgpa = (
                      SELECT MAX(sr2.sgpa)
                      FROM semester_results sr2
                      WHERE sr2.semester_id = %s
                        AND sr2.sgpa IS NOT NULL
                  )
                ORDER BY st.regdno
            """, (semester, semester))

            semester_toppers = cursor.fetchall()


        # 6. BRANCH-WISE TOPPERS: HIGHEST SGPA IN EVERY DEPARTMENT
        elif view == "branch_toppers" and semester:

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
                WHERE sr.semester_id = %s
                  AND sr.sgpa IS NOT NULL
                  AND sr.sgpa = (
                      SELECT MAX(sr2.sgpa)
                      FROM semester_results sr2
                      JOIN students st2
                          ON sr2.student_id = st2.student_id
                      WHERE st2.branch = st.branch
                        AND sr2.semester_id = sr.semester_id
                        AND sr2.sgpa IS NOT NULL
                  )
                ORDER BY st.branch, st.regdno
            """, (semester,))

            branch_toppers = cursor.fetchall()


        # 7. OVERALL COLLEGE RANKING
        elif view == "overall_ranking":

            overall_toppers = get_student_rankings(cursor)


        # 8. BRANCH-WISE RANKING
        elif view == "branch_ranking" and branch:

            branch_rankings = get_student_rankings(
                cursor,
                branch
            )


        # 9. SEND DATA TO HTML
        return render_template(
            "index.html",

            view=view,
            branch=branch,
            semester=semester,

            departments=departments,
            semesters=semesters,
            department_names=DEPARTMENTS,

            total_students=total_students,
            total_semesters=total_semesters,
            total_results=total_results,
            total_branches=total_branches,

            semester_toppers=semester_toppers,
            branch_toppers=branch_toppers,
            overall_toppers=overall_toppers,
            branch_rankings=branch_rankings,
            prediction=prediction,
            prediction_error=prediction_error,
            regdno=regdno
        )

    finally:
        cursor.close()
        db.close()



# EXCEL REPORT EXPORTS
@app.route("/export/<report_type>")
def export_report(report_type):
    semester = request.args.get("semester", "").strip()
    branch = request.args.get("branch", "").strip()
    db = get_connection()
    cursor = db.cursor(dictionary=True)
    try:
        if report_type == "semester_toppers":
            if not semester: abort(400, "Select a semester first.")
            cursor.execute("""SELECT sem.semester_code, st.student_name, st.regdno, st.branch, sr.sgpa
                FROM semester_results sr JOIN students st ON sr.student_id=st.student_id
                JOIN semesters sem ON sr.semester_id=sem.semester_id
                WHERE sr.semester_id=%s AND sr.sgpa IS NOT NULL AND sr.sgpa=(
                    SELECT MAX(s2.sgpa) FROM semester_results s2 WHERE s2.semester_id=%s AND s2.sgpa IS NOT NULL)
                ORDER BY st.regdno""", (semester, semester))
            data=cursor.fetchall(); headers=["Semester","Student Name","Register Number","Department","SGPA"]
            rows=[[r["semester_code"],r["student_name"],r["regdno"],DEPARTMENTS.get(r["branch"],r["branch"]),float(r["sgpa"])] for r in data]
            title="Semester-wise College Toppers"
        elif report_type == "branch_toppers":
            if not semester: abort(400, "Select a semester first.")
            cursor.execute("""SELECT sem.semester_code, st.branch, st.student_name, st.regdno, sr.sgpa
                FROM semester_results sr JOIN students st ON sr.student_id=st.student_id
                JOIN semesters sem ON sr.semester_id=sem.semester_id
                WHERE sr.semester_id=%s AND sr.sgpa IS NOT NULL AND sr.sgpa=(
                    SELECT MAX(s2.sgpa) FROM semester_results s2 JOIN students st2 ON s2.student_id=st2.student_id
                    WHERE st2.branch=st.branch AND s2.semester_id=sr.semester_id AND s2.sgpa IS NOT NULL)
                ORDER BY st.branch,st.regdno""", (semester,))
            data=cursor.fetchall(); headers=["Semester","Department","Student Name","Register Number","SGPA"]
            rows=[[r["semester_code"],DEPARTMENTS.get(r["branch"],r["branch"]),r["student_name"],r["regdno"],float(r["sgpa"])] for r in data]
            title="Department-wise Semester Toppers"
        elif report_type == "overall_ranking":
            data=get_student_rankings(cursor)
            headers=["Rank","Student Name","Register Number","Department","Admission Type","Average SGPA","Semesters"]
            rows=[[r["student_rank"],r["student_name"],r["regdno"],DEPARTMENTS.get(r["branch"],r["branch"] or "Unknown"),r["admission_type"],float(r["average_sgpa"]),f'{r["completed_semesters"]}/{4 if str(r["admission_type"]).startswith("L24") else 6}'] for r in data]
            title="Combined Overall College Ranking"
        elif report_type == "branch_ranking":
            if not branch: abort(400, "Select a department first.")
            data=get_student_rankings(cursor,branch)
            headers=["Rank","Student Name","Register Number","Department","Admission Type","Average SGPA","Semesters"]
            rows=[[r["student_rank"],r["student_name"],r["regdno"],DEPARTMENTS.get(r["branch"],r["branch"] or "Unknown"),r["admission_type"],float(r["average_sgpa"]),f'{r["completed_semesters"]}/{4 if str(r["admission_type"]).startswith("L24") else 6}'] for r in data]
            title=f'{DEPARTMENTS.get(branch,branch)} Student Ranking'
        else: abort(404)
        wb=Workbook(); ws=wb.active; ws.title="Results"
        ws.append([title]); ws.merge_cells(start_row=1,start_column=1,end_row=1,end_column=len(headers))
        ws["A1"].font=Font(bold=True,size=14,color="FFFFFF"); ws["A1"].fill=PatternFill("solid",fgColor="244A8F")
        ws["A1"].alignment=Alignment(horizontal="center"); ws.append(headers)
        for c in ws[2]: c.font=Font(bold=True,color="FFFFFF"); c.fill=PatternFill("solid",fgColor="4472C4")
        for row in rows: ws.append(row)
        ws.freeze_panes="A3"; ws.auto_filter.ref=ws.dimensions
        # Set widths using column indexes so merged title cells do not cause errors.
        from openpyxl.utils import get_column_letter
        for col_idx in range(1, len(headers) + 1):
            values = [ws.cell(row=row_idx, column=col_idx).value
                      for row_idx in range(2, ws.max_row + 1)]
            max_length = max((len(str(value or "")) for value in values), default=0)
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_length + 3, 14), 36)
        output=BytesIO(); wb.save(output); output.seek(0)
        return send_file(output,as_attachment=True,download_name=report_type+"_report.xlsx",mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    finally:
        cursor.close(); db.close()



# HYBRID AI CHAT AGENT
# OpenAI handles language and reasoning; allow-listed Python tools retrieve
# verified, read-only college data from MySQL. The model never writes SQL.
CHAT_TOOLS = [
    {
        "type": "function",
        "name": "lookup_student",
        "description": "Look up one student by exact registration number and return their recorded semester SGPA results and provisional average SGPA. Use for questions about an individual student.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"regdno": {"type": "string", "description": "Student registration number"}},
            "required": ["regdno"],
            "additionalProperties": False
        }
    },
    {
        "type": "function",
        "name": "get_overall_ranking",
        "description": "Get the combined college ranking using the system's provisional average SGPA method. R23 students require six semesters; L24 students require four semesters. This is not official credit-weighted CGPA.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "Number of top students, from 1 to 20"}},
            "required": ["limit"],
            "additionalProperties": False
        }
    },
    {
        "type": "function",
        "name": "get_branch_ranking",
        "description": "Get the ranking within one department/branch using provisional average SGPA. Accept branch code or common name such as AIT/IT, ACS/CSE, AEC/ECE, AEE/EEE, ACB/Cyber Security, ACM/AI ML, ADS/Data Science, AME/Mechanical, ACE/Civil.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "branch": {"type": "string", "description": "Department code or name"},
                "limit": {"type": "integer", "description": "Number of top students, from 1 to 20"}
            },
            "required": ["branch", "limit"],
            "additionalProperties": False
        }
    },
    {
        "type": "function",
        "name": "get_semester_toppers",
        "description": "Get the student or tied students with the highest SGPA across the whole college for a semester.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"semester_code": {"type": "string", "enum": ["1-1", "1-2", "2-1", "2-2", "3-1", "3-2"]}},
            "required": ["semester_code"],
            "additionalProperties": False
        }
    },
    {
        "type": "function",
        "name": "get_branch_toppers",
        "description": "Get the highest-SGPA student or tied students in each department for a selected semester.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"semester_code": {"type": "string", "enum": ["1-1", "1-2", "2-1", "2-2", "3-1", "3-2"]}},
            "required": ["semester_code"],
            "additionalProperties": False
        }
    },
    {
        "type": "function",
        "name": "get_branch_statistics",
        "description": "Get student count, recorded semester-result count and average recorded SGPA for one department, or all departments when branch is ALL. The average is across recorded semester results, not official CGPA.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"branch": {"type": "string", "description": "Department code/name or ALL"}},
            "required": ["branch"],
            "additionalProperties": False
        }
    },
    {
        "type": "function",
        "name": "get_semester_statistics",
        "description": "Get count of students with a recorded SGPA, average SGPA, highest SGPA and lowest SGPA for a semester.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"semester_code": {"type": "string", "enum": ["1-1", "1-2", "2-1", "2-2", "3-1", "3-2"]}},
            "required": ["semester_code"],
            "additionalProperties": False
        }
    }
]


def _normalise_branch(value):
    raw = str(value or "").strip().lower()
    if raw in ("all", "all branches", "all departments", "college"):
        return "ALL"
    aliases = {
        "it": "AIT", "information technology": "AIT", "ait": "AIT",
        "ece": "AEC", "electronics and communication": "AEC",
        "electronics and communication engineering": "AEC", "aec": "AEC",
        "eee": "AEE", "electrical and electronics": "AEE",
        "electrical and electronics engineering": "AEE", "aee": "AEE",
        "cyber security": "ACB", "cybersecurity": "ACB", "acb": "ACB",
        "cse": "ACS", "computer science": "ACS",
        "computer science engineering": "ACS", "acs": "ACS",
        "aiml": "ACM", "ai ml": "ACM", "artificial intelligence and machine learning": "ACM", "acm": "ACM",
        "ds": "ADS", "data science": "ADS", "ads": "ADS",
        "mechanical": "AME", "mechanical engineering": "AME", "ame": "AME",
        "civil": "ACE", "civil engineering": "ACE", "ace": "ACE"
    }
    return aliases.get(raw, str(value or "").strip().upper())


def _rows_as_plain_data(rows):
    # Convert MySQL Decimal/date-like values into JSON-safe strings/numbers.
    return json.loads(json.dumps(rows, default=str))


def _run_college_tool(name, args):
    """Execute only the fixed, read-only database functions exposed to the model."""
    db = None
    cursor = None
    try:
        db = get_connection()
        cursor = db.cursor(dictionary=True)

        if name == "lookup_student":
            regdno = str(args.get("regdno", "")).strip()
            if not regdno or len(regdno) > 30:
                return {"error": "A valid registration number is required."}
            cursor.execute("""
                SELECT student_id, student_name, regdno, branch
                FROM students
                WHERE UPPER(regdno) = UPPER(%s)
                LIMIT 1
            """, (regdno,))
            student = cursor.fetchone()
            if not student:
                return {"found": False, "message": "No student found with that registration number."}
            cursor.execute("""
                SELECT sem.semester_code, sr.sgpa
                FROM semester_results sr
                JOIN semesters sem ON sem.semester_id = sr.semester_id
                WHERE sr.student_id = %s
                ORDER BY sem.semester_id
            """, (student["student_id"],))
            results = cursor.fetchall()
            valid = [float(r["sgpa"]) for r in results if r["sgpa"] is not None]
            student.pop("student_id", None)
            student["department"] = DEPARTMENTS.get(student.get("branch"), student.get("branch"))
            student["semester_results"] = [
                {"semester": r["semester_code"], "sgpa": float(r["sgpa"]) if r["sgpa"] is not None else None}
                for r in results
            ]
            student["provisional_average_sgpa"] = round(sum(valid) / len(valid), 3) if valid else None
            student["average_note"] = "Simple average of recorded semester SGPAs; not official credit-weighted CGPA."
            return {"found": True, "student": student}

        if name in ("get_overall_ranking", "get_branch_ranking"):
            limit = max(1, min(int(args.get("limit", 10)), 20))
            branch = None
            if name == "get_branch_ranking":
                branch = _normalise_branch(args.get("branch"))
                if branch not in DEPARTMENTS:
                    return {"error": "Unknown department. Use a valid branch code or department name."}
            records = get_student_rankings(cursor, branch)
            clean = []
            for row in records[:limit]:
                clean.append({
                    "rank": int(row["student_rank"]),
                    "student_name": row["student_name"],
                    "regdno": row["regdno"],
                    "branch": row["branch"],
                    "department": DEPARTMENTS.get(row["branch"], row["branch"]),
                    "admission_type": row["admission_type"],
                    "average_sgpa": float(row["average_sgpa"]),
                    "completed_semesters": int(row["completed_semesters"])
                })
            return {
                "ranking_type": "overall college" if branch is None else "branch",
                "branch": branch,
                "method": "provisional average SGPA; not official credit-weighted CGPA",
                "results": clean
            }

        if name == "get_semester_toppers":
            code = str(args.get("semester_code", ""))
            cursor.execute("""
                SELECT st.student_name, st.regdno, st.branch, sem.semester_code,
                       sr.sgpa
                FROM semester_results sr
                JOIN students st ON st.student_id = sr.student_id
                JOIN semesters sem ON sem.semester_id = sr.semester_id
                WHERE sem.semester_code = %s
                  AND sr.sgpa IS NOT NULL
                  AND sr.sgpa = (
                    SELECT MAX(sr2.sgpa)
                    FROM semester_results sr2
                    JOIN semesters sem2 ON sem2.semester_id = sr2.semester_id
                    WHERE sem2.semester_code = %s AND sr2.sgpa IS NOT NULL
                  )
                ORDER BY st.regdno
            """, (code, code))
            rows = cursor.fetchall()
            for row in rows:
                row["department"] = DEPARTMENTS.get(row["branch"], row["branch"])
                row["sgpa"] = float(row["sgpa"])
            return {"semester": code, "toppers": rows}

        if name == "get_branch_toppers":
            code = str(args.get("semester_code", ""))
            cursor.execute("""
                SELECT sem.semester_code, st.branch, st.student_name,
                       st.regdno, sr.sgpa
                FROM semester_results sr
                JOIN students st ON st.student_id = sr.student_id
                JOIN semesters sem ON sem.semester_id = sr.semester_id
                WHERE sem.semester_code = %s
                  AND sr.sgpa IS NOT NULL
                  AND sr.sgpa = (
                    SELECT MAX(sr2.sgpa)
                    FROM semester_results sr2
                    JOIN students st2 ON st2.student_id = sr2.student_id
                    JOIN semesters sem2 ON sem2.semester_id = sr2.semester_id
                    WHERE st2.branch = st.branch
                      AND sem2.semester_code = sem.semester_code
                      AND sr2.sgpa IS NOT NULL
                  )
                ORDER BY st.branch, st.regdno
            """, (code,))
            rows = cursor.fetchall()
            for row in rows:
                row["department"] = DEPARTMENTS.get(row["branch"], row["branch"])
                row["sgpa"] = float(row["sgpa"])
            return {"semester": code, "branch_toppers": rows}

        if name == "get_branch_statistics":
            branch = _normalise_branch(args.get("branch"))
            if branch != "ALL" and branch not in DEPARTMENTS:
                return {"error": "Unknown department. Use a valid department or ALL."}
            where = "" if branch == "ALL" else "WHERE st.branch = %s"
            params = () if branch == "ALL" else (branch,)
            cursor.execute(f"""
                SELECT st.branch,
                       COUNT(DISTINCT st.student_id) AS student_count,
                       COUNT(sr.sgpa) AS recorded_sgpa_count,
                       ROUND(AVG(sr.sgpa), 3) AS average_recorded_sgpa
                FROM students st
                LEFT JOIN semester_results sr ON sr.student_id = st.student_id
                {where}
                GROUP BY st.branch
                ORDER BY st.branch
            """, params)
            rows = cursor.fetchall()
            for row in rows:
                row["department"] = DEPARTMENTS.get(row["branch"], row["branch"])
                row["student_count"] = int(row["student_count"])
                row["recorded_sgpa_count"] = int(row["recorded_sgpa_count"])
                row["average_recorded_sgpa"] = (
                    float(row["average_recorded_sgpa"])
                    if row["average_recorded_sgpa"] is not None else None
                )
            return {"scope": branch, "statistics": rows,
                    "note": "Average is across recorded semester SGPA rows, not official CGPA."}

        if name == "get_semester_statistics":
            code = str(args.get("semester_code", ""))
            cursor.execute("""
                SELECT sem.semester_code,
                       COUNT(sr.sgpa) AS students_with_sgpa,
                       ROUND(AVG(sr.sgpa), 3) AS average_sgpa,
                       MAX(sr.sgpa) AS highest_sgpa,
                       MIN(sr.sgpa) AS lowest_sgpa
                FROM semesters sem
                LEFT JOIN semester_results sr ON sr.semester_id = sem.semester_id
                WHERE sem.semester_code = %s
                GROUP BY sem.semester_code
            """, (code,))
            row = cursor.fetchone()
            if not row:
                return {"error": "Semester not found."}
            for key in ("average_sgpa", "highest_sgpa", "lowest_sgpa"):
                row[key] = float(row[key]) if row[key] is not None else None
            row["students_with_sgpa"] = int(row["students_with_sgpa"])
            return row

        return {"error": "Tool not available."}

    except Exception:
        app.logger.exception("College database tool failed: %s", name)
        return {"error": "The college database query failed. Check the Flask terminal."}
    finally:
        if cursor is not None:
            cursor.close()
        if db is not None and db.is_connected():
            db.close()


@app.route("/api/chat", methods=["POST"])
def ai_chat():
    payload = request.get_json(silent=True) or {}
    question = str(payload.get("message", "")).strip()
    if not question:
        return {"error": "Please enter a question."}, 400
    if len(question) > 1000:
        return {"error": "Please keep your question under 1,000 characters."}, 400

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {"error": "OpenAI API key is missing. Add a newly generated key to your local .env file."}, 500

    # Accept only short user/assistant text history from this chat widget.
    history = payload.get("history", [])
    if not isinstance(history, list):
        history = []
    safe_history = []
    for item in history[-10:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = str(item.get("content", "")).strip()
        if role in ("user", "assistant") and content and len(content) <= 1000:
            safe_history.append({"role": role, "content": content})
    safe_history.append({"role": "user", "content": question})

    instructions = """
You are the Hybrid College Result Analysis Assistant.
You can answer general questions using your general knowledge.
For any question asking about this college's actual students, marks, SGPA, CGPA,
semester results, toppers, rankings, branch statistics, or college result data,
you MUST call the relevant read-only database function. Never guess or invent
college records. Base all college-specific facts and numbers only on tool output.
If the database tool returns no record or an error, say so clearly.
The system's overall and branch rankings use a provisional simple average of
recorded semester SGPAs, with R23 students expected to have six semester records
and L24 students expected to have four. This is NOT official credit-weighted CGPA.
Do not call average SGPA "official CGPA". Explain that distinction when relevant.
Never generate SQL, request database credentials, or attempt to change records.
If a question mixes college data and general explanation, retrieve the college
data first, then explain it clearly. Keep answers friendly, accurate, and concise.
"""

    try:
        client = OpenAI(api_key=api_key, timeout=40.0, max_retries=1)
        model = os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini"
        input_items = safe_history

        # Bounded tool loop: the model can request only the functions defined above.
        for _ in range(4):
            response = client.responses.create(
                model=model,
                instructions=instructions,
                tools=CHAT_TOOLS,
                input=input_items,
                parallel_tool_calls=False
            )
            calls = [item for item in response.output if getattr(item, "type", None) == "function_call"]
            if not calls:
                answer = (response.output_text or "").strip()
                if not answer:
                    return {"error": "The AI returned an empty response. Please try again."}, 502
                return {"reply": answer}, 200

            input_items.extend(response.output)
            for call in calls:
                try:
                    arguments = json.loads(call.arguments or "{}")
                    result = _run_college_tool(call.name, arguments)
                except Exception:
                    app.logger.exception("Invalid AI tool call")
                    result = {"error": "The requested database operation could not be completed."}
                input_items.append({
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": json.dumps(result, ensure_ascii=False, default=str)
                })

        return {"error": "The assistant reached its database-tool limit. Please make the question more specific."}, 502

    except Exception as e:
        app.logger.exception("Hybrid AI chat request failed")
        error_name = type(e).__name__
        if error_name in ("AuthenticationError", "PermissionDeniedError"):
            message = "OpenAI rejected the API key or its permissions. Check the active key in .env."
        elif error_name == "RateLimitError":
            message = "OpenAI API quota or billing limit reached. Check API billing and usage limits."
        elif error_name == "NotFoundError":
            message = "The configured OpenAI model is unavailable. Check OPENAI_MODEL in .env."
        elif error_name in ("APIConnectionError", "APITimeoutError"):
            message = "Could not connect to OpenAI. Check your internet connection."
        else:
            message = f"OpenAI request failed ({error_name}). Check the Flask terminal."
        return {"error": message, "error_type": error_name}, 502


# Ensure API failures return JSON, not Flask's default HTML error page.
@app.errorhandler(404)
def handle_not_found(error):
    if request.path.startswith("/api/"):
        return {"error": "API endpoint not found. Check the requested URL."}, 404
    return error

@app.errorhandler(500)
def handle_internal_error(error):
    if request.path.startswith("/api/"):
        app.logger.exception("Unhandled API error")
        return {"error": "Internal server error in the API. Check the Flask terminal."}, 500
    return error


# STUDENT PROFILE PAGE
@app.route("/student/<regdno>")
def student_details(regdno):

    db = get_connection()
    cursor = db.cursor(dictionary=True)

    try:

        cursor.execute("""
            SELECT
                student_id,
                student_name,
                regdno,
                branch
            FROM students
            WHERE regdno = %s
        """, (regdno,))

        student = cursor.fetchone()

        if not student:
            return "Student not found", 404


        # ADMISSION TYPE
        student["admission_type"] = (
            "L24 - Lateral Entry"
            if student["regdno"].startswith("L24")
            else "R23 - Regular"
        )


        # STUDENT SEMESTER RESULTS
        cursor.execute("""
            SELECT
                sem.semester_code,
                sr.sgpa

            FROM semester_results sr

            JOIN semesters sem
                ON sr.semester_id = sem.semester_id

            WHERE sr.student_id = %s

            ORDER BY sem.semester_id
        """, (student["student_id"],))

        results = cursor.fetchall()


        # PROVISIONAL AVERAGE SGPA
        valid_sgpas = [
            float(row["sgpa"])
            for row in results
            if row["sgpa"] is not None
        ]

        average_sgpa = (
            round(sum(valid_sgpas) / len(valid_sgpas), 3)
            if valid_sgpas
            else None
        )


        return render_template(
            "student.html",
            student=student,
            results=results,
            average_sgpa=average_sgpa,
            department_names=DEPARTMENTS
        )

    finally:
        cursor.close()
        db.close()


# STUDENT SEARCH
@app.route("/search")
def search_student():

    regdno = request.args.get("regdno", "").strip()

    if not regdno:
        return redirect(url_for("dashboard"))

    return redirect(
        url_for("student_details", regdno=regdno)
    )


# RUN FLASK APPLICATION
if __name__ == "__main__":
    app.run(debug=True)
