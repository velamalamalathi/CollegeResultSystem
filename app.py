from flask import Flask, render_template, request, redirect, url_for, send_file, abort, session, flash
from functools import wraps
from datetime import timedelta
from werkzeug.security import generate_password_hash, check_password_hash
from flask_wtf.csrf import CSRFProtect, CSRFError
import mysql.connector
import os
import json
import re
import unicodedata
import time
import secrets
from dotenv import load_dotenv
from google import genai
from google.genai import types
from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from ml_predictor import predict_next_sgpa

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(dotenv_path=os.path.join(BASE_DIR, ".env"), override=True)
from config import Config

app = Flask(
    __name__,
    static_folder=os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "app",
        "static"
    ),
    static_url_path="/static"
)

app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)
csrf = CSRFProtect(app)
AUTH_TABLE_READY = False

# GEMINI AI CONFIGURATION
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"

if not GEMINI_API_KEY:
    raise RuntimeError("GEMINI_API_KEY is missing from the .env file.")

gemini_client = genai.Client(api_key=GEMINI_API_KEY)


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


# AUTHENTICATION AND ROLE MANAGEMENT
# The users table is separate from the existing students/results tables.
def ensure_auth_tables():
    global AUTH_TABLE_READY
    if AUTH_TABLE_READY:
        return
    db = get_connection()
    cursor = db.cursor()
    try:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INT AUTO_INCREMENT PRIMARY KEY,
                username VARCHAR(80) NOT NULL UNIQUE,
                password_hash VARCHAR(255) NOT NULL,
                role VARCHAR(20) NOT NULL,
                student_id INT NULL UNIQUE,
                branch VARCHAR(10) NULL,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT chk_users_role CHECK (role IN ('admin','faculty','student'))
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        db.commit()

        # Safe migration for existing installations: add first-login password flag.
        cursor.execute("""
            SELECT COUNT(*) AS column_exists
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'users'
              AND COLUMN_NAME = 'must_change_password'
        """)
        migration_row = cursor.fetchone()
        if isinstance(migration_row, dict):
            column_exists = migration_row.get("column_exists", 0)
        else:
            column_exists = migration_row[0] if migration_row else 0
        if not column_exists:
            cursor.execute("""
                ALTER TABLE users
                ADD COLUMN must_change_password TINYINT(1) NOT NULL DEFAULT 0
            """)
            db.commit()

        # Safe migration: add the contact email column used by student registration.
        cursor.execute("""
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'users'
              AND COLUMN_NAME = 'email'
        """)
        email_exists_row = cursor.fetchone()
        if not (email_exists_row and email_exists_row[0]):
            cursor.execute("ALTER TABLE users ADD COLUMN email VARCHAR(254) NULL")
            db.commit()

        # Permit one account per email address; MySQL allows multiple NULL values.
        cursor.execute("""
            SELECT COUNT(*)
            FROM information_schema.STATISTICS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'users'
              AND INDEX_NAME = 'uq_users_email'
        """)
        email_index_row = cursor.fetchone()
        if not (email_index_row and email_index_row[0]):
            cursor.execute("ALTER TABLE users ADD UNIQUE KEY uq_users_email (email)")
            db.commit()

        # Explicitly distinguish public student registrations from ordinary accounts.
        cursor.execute("""
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'users'
              AND COLUMN_NAME = 'registration_status'
        """)
        registration_status_column = cursor.fetchone()
        if not (registration_status_column and registration_status_column[0]):
            cursor.execute("""
                ALTER TABLE users
                ADD COLUMN registration_status VARCHAR(20) NOT NULL DEFAULT 'approved'
            """)
            db.commit()

        # No manual approval workflow: convert any earlier public student
        # registrations from pending to approved and activate them.
        cursor.execute("""
            UPDATE users
            SET registration_status = 'approved',
                is_active = 1
            WHERE role = 'student'
              AND registration_status = 'pending'
        """)
        db.commit()

        # Create the first administrator once, using credentials supplied in .env.
        # Remove ADMIN_PASSWORD from .env after the first admin is created.
        admin_username = os.getenv("ADMIN_USERNAME", "").strip()
        admin_password = os.getenv("ADMIN_PASSWORD", "")
        if admin_username and admin_password:
            cursor.execute("SELECT user_id FROM users WHERE role='admin' LIMIT 1")
            if cursor.fetchone() is None:
                cursor.execute(
                    "INSERT INTO users (username,password_hash,role) VALUES (%s,%s,'admin')",
                    (admin_username, generate_password_hash(admin_password))
                )
                db.commit()
                app.logger.info("Initial administrator account created: %s", admin_username)
        AUTH_TABLE_READY = True
    finally:
        cursor.close()
        db.close()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def roles_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("user_id"):
                return redirect(url_for("login", next=request.path))
            if session.get("role") not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def safe_next_url(target):
    # Only allow local application paths after login.
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("home")


@app.before_request
def prepare_authentication():
    # Initialise the auth table lazily on the first request, not at import time.
    if request.endpoint not in ("static",):
        ensure_auth_tables()
    # Re-check account status so an administrator's disable action takes effect
    # on the next request, even if that account already had an open session.
    if request.endpoint not in ("static",) and session.get("user_id"):
        db = get_connection()
        cursor = db.cursor(dictionary=True)
        try:
            cursor.execute("SELECT username,role,student_id,branch,is_active,must_change_password FROM users WHERE user_id=%s", (session["user_id"],))
            account = cursor.fetchone()
            if not account or not account["is_active"]:
                session.clear()
            else:
                session["username"] = account["username"]
                session["role"] = account["role"]
                session["student_id"] = account["student_id"]
                session["branch"] = account["branch"]
                session["must_change_password"] = bool(account["must_change_password"])
                if account["must_change_password"] and request.endpoint not in ("change_password", "logout"):
                    return redirect(url_for("change_password"))
        finally:
            cursor.close()
            db.close()


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("home"))

    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        selected_role = request.form.get("role", "").strip().lower()

        db = get_connection()
        cursor = db.cursor(dictionary=True)
        try:
            cursor.execute("""
                SELECT user_id, username, password_hash, role, student_id, branch,
                       is_active, must_change_password, email
                FROM users
                WHERE username=%s
                LIMIT 1
            """, (username,))
            user = cursor.fetchone()
        finally:
            cursor.close()
            db.close()

        password_matches = bool(
            user and check_password_hash(user["password_hash"], password)
        )
        if (user and selected_role in ("admin", "faculty", "student")
                and user["role"] == selected_role and password_matches):
            if not user["is_active"]:
                error = "This account is disabled. Please contact your administrator."
            else:
                session.clear()
                session.permanent = True
                session["user_id"] = user["user_id"]
                session["username"] = user["username"]
                session["role"] = user["role"]
                session["student_id"] = user["student_id"]
                session["branch"] = user["branch"]
                session["must_change_password"] = bool(user["must_change_password"])

                if user["must_change_password"]:
                    return redirect(url_for("change_password"))
                if user["role"] == "student":
                    return redirect(url_for("my_results"))
                return redirect(safe_next_url(
                    request.args.get("next") or request.form.get("next")
                ))

        if not error:
            error = "Invalid username or password. Check your selected login portal."
    return render_template("login.html", error=error)


def normalize_student_name(value):
    """Normalize a name for comparison without changing the stored name."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    # Ignore case, whitespace, punctuation and invisible formatting marks.
    # Letters and digits must still match exactly.
    return "".join(char.casefold() for char in text if char.isalnum())


@app.route("/register", methods=["GET", "POST"])
def student_register():
    if session.get("user_id"):
        return redirect(url_for("home"))

    error = None
    if request.method == "POST":
        full_name = " ".join(request.form.get("full_name", "").split())
        regdno = request.form.get("regdno", "").strip().upper()
        email = request.form.get("email", "").strip().lower()
        branch = request.form.get("branch", "").strip().upper()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not full_name or not regdno or not email or not branch:
            error = "Please complete all required fields."
        elif branch not in DEPARTMENTS:
            error = "Please select a valid department."
        elif ("@" not in email or "." not in email.rsplit("@", 1)[-1] or any(ch.isspace() for ch in email)):
            error = "Enter a valid email address."
        elif len(password) < 8:
            error = "Password must contain at least 8 characters."
        elif password != confirm_password:
            error = "The passwords do not match."

        if not error:
            db = get_connection()
            cursor = db.cursor(dictionary=True)
            try:
                cursor.execute("""
                    SELECT student_id, student_name, regdno, branch
                    FROM students
                    WHERE UPPER(TRIM(regdno)) = UPPER(%s)
                    LIMIT 1
                """, (regdno,))
                student = cursor.fetchone()

                if not student:
                    error = "We could not find this registration number. Check it or contact your college administrator."
                else:
                    submitted_name = normalize_student_name(full_name)
                    stored_name = normalize_student_name(student.get("student_name"))

                    if not submitted_name or submitted_name != stored_name:
                        error = "The name does not match the college student record."
                    elif (student.get("branch") or "").strip().upper() != branch:
                        error = "The selected department does not match the college student record."

                if not error:
                    cursor.execute("""
                        SELECT user_id FROM users
                        WHERE student_id=%s OR username=%s
                        LIMIT 1
                    """, (student["student_id"], student["regdno"]))
                    existing = cursor.fetchone()
                    if existing:
                        error = "An account already exists for this student. Please use Student Login or contact Admin."

                if not error:
                    cursor.execute("""
                        INSERT INTO users
                            (username, password_hash, role, student_id, branch,
                             is_active, must_change_password, email, registration_status)
                        VALUES (%s, %s, 'student', %s, %s, 1, 0, %s, 'approved')
                    """, (
                        student["regdno"],
                        generate_password_hash(password),
                        student["student_id"],
                        student["branch"],
                        email
                    ))
                    db.commit()
                    flash(
                        "Your student account has been created successfully. You can sign in now.",
                        "success"
                    )
                    return redirect(url_for("login", role="student"))
            except mysql.connector.IntegrityError:
                db.rollback()
                error = "This registration number or email is already registered. Please contact Admin."
            except mysql.connector.Error:
                db.rollback()
                app.logger.exception("Student self-registration failed")
                error = "Registration could not be completed due to a database error. Please try again or contact Admin."
            finally:
                cursor.close()
                db.close()

    return render_template(
        "student_register.html",
        departments=DEPARTMENTS,
        error=error
    )


# Public registration helper: return limited name-only suggestions within a
# selected department. Registration still validates the exact student record.
_NAME_SUGGESTION_HITS = {}
_NAME_SUGGESTION_WINDOW_SECONDS = 60
_NAME_SUGGESTION_MAX_REQUESTS = 25


@app.post("/api/student-name-suggestions")
def student_name_suggestions():
    payload = request.get_json(silent=True) or {}
    branch = str(payload.get("branch", "")).strip().upper()
    query = str(payload.get("query", "")).strip()

    if branch not in DEPARTMENTS:
        return {"suggestions": []}, 400

    # Require at least three characters to avoid broad directory disclosure.
    if len(query) < 3 or len(query) > 60:
        return {"suggestions": []}, 200

    # Small in-process throttle for the public autocomplete endpoint.
    # For a multi-worker production deployment, enforce rate limits at the proxy.
    now = time.monotonic()
    client_key = request.remote_addr or "unknown"
    recent = [
        stamp for stamp in _NAME_SUGGESTION_HITS.get(client_key, [])
        if now - stamp < _NAME_SUGGESTION_WINDOW_SECONDS
    ]
    if len(recent) >= _NAME_SUGGESTION_MAX_REQUESTS:
        _NAME_SUGGESTION_HITS[client_key] = recent
        return {"suggestions": [], "message": "Please wait a moment and try again."}, 429

    recent.append(now)
    _NAME_SUGGESTION_HITS[client_key] = recent

    # Escape SQL LIKE wildcard characters so the input is treated as a prefix.
    safe_query = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    db = get_connection()
    cursor = db.cursor()
    try:
        cursor.execute("""
            SELECT DISTINCT student_name
            FROM students
            WHERE branch = %s
              AND student_name IS NOT NULL
              AND TRIM(student_name) <> ''
              AND student_name LIKE %s
            ORDER BY student_name
            LIMIT 8
        """, (branch, safe_query + "%"))
        names = [row[0] for row in cursor.fetchall() if row and row[0]]
        return {"suggestions": names}
    except mysql.connector.Error:
        app.logger.exception("Student name suggestions lookup failed")
        return {"suggestions": [], "message": "Name suggestions are temporarily unavailable."}, 500
    finally:
        cursor.close()
        db.close()


@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    error = None
    if request.method == "POST":
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        if len(new_password) < 8:
            error = "Your new password must contain at least 8 characters."
        elif new_password != confirm_password:
            error = "The new passwords do not match."
        else:
            db = get_connection()
            cursor = db.cursor()
            try:
                cursor.execute(
                    "UPDATE users SET password_hash=%s, must_change_password=0 WHERE user_id=%s",
                    (generate_password_hash(new_password), session["user_id"])
                )
                db.commit()
                session["must_change_password"] = False
                flash("Password changed successfully. You can now use your new password.", "success")
                return redirect(url_for("my_results") if session.get("role") == "student" else url_for("home"))
            finally:
                cursor.close()
                db.close()
    return render_template("change_password.html", error=error)


@app.post("/logout")
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("dashboard"))


@app.route("/home")
@login_required
def home():
    if session.get("role") == "student":
        return redirect(url_for("my_results"))
    return redirect(url_for("dashboard"))


@app.route("/my-results")
@roles_required("student")
def my_results():
    # The student_id comes only from the authenticated session, never from the URL.
    student_id = session.get("student_id")
    if not student_id:
        abort(403)

    db = get_connection()
    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute("""
            SELECT
                st.student_id,
                st.student_name,
                st.regdno,
                st.branch,
                u.email
            FROM students st
            LEFT JOIN users u
                ON u.student_id = st.student_id
               AND u.role = 'student'
            WHERE st.student_id = %s
            LIMIT 1
        """, (student_id,))
        student = cursor.fetchone()

        if not student:
            abort(404, "Student account is not linked to a student record.")

        student["department"] = DEPARTMENTS.get(
            student.get("branch"), student.get("branch") or "Not available"
        )
        regdno = str(student.get("regdno") or "").upper()
        student["admission_type"] = (
            "Lateral Entry" if regdno.startswith("L24")
            else "Regular / Other Batch"
        )

        cursor.execute("""
            SELECT
                sem.semester_id,
                sem.semester_code,
                sr.sgpa
            FROM semester_results sr
            JOIN semesters sem ON sem.semester_id = sr.semester_id
            WHERE sr.student_id = %s
            ORDER BY sem.semester_id
        """, (student_id,))
        results = cursor.fetchall()

        # Subject-level detail is optional for older installations. If the
        # subject_results table has been imported, show marks and pass status.
        cursor.execute("SHOW TABLES LIKE 'subject_results'")
        subject_table_available = cursor.fetchone() is not None

        subject_rows = []
        subject_stats = {}
        subject_catalogue_available = False
        if subject_table_available:
            # The catalogue is optional. Only display a real subject name when
            # the branch + semester + slot mapping has been explicitly verified.
            cursor.execute("SHOW TABLES LIKE 'subject_catalogue'")
            subject_catalogue_available = cursor.fetchone() is not None

            if subject_catalogue_available:
                cursor.execute("""
                    SELECT
                        sem.semester_id,
                        sem.semester_code,
                        sr.subject_slot,
                        sr.external_marks,
                        sr.external_status,
                        sr.internal_marks,
                        sr.total_marks,
                        sr.credits,
                        sr.grade_point,
                        sr.result_status,
                        sc.subject_code AS mapped_subject_code,
                        sc.subject_name AS mapped_subject_name,
                        sc.subject_type AS mapped_subject_type
                    FROM subject_results sr
                    JOIN semesters sem ON sem.semester_id = sr.semester_id
                    LEFT JOIN subject_catalogue sc
                      ON sc.branch_code = %s
                     AND sc.semester_code = sem.semester_code
                     AND sc.subject_slot = sr.subject_slot
                     AND sc.slot_mapping_verified = 1
                    WHERE sr.student_id = %s
                    ORDER BY sem.semester_id, sr.subject_slot
                """, (student.get("branch"), student_id))
            else:
                cursor.execute("""
                    SELECT
                        sem.semester_id,
                        sem.semester_code,
                        sr.subject_slot,
                        sr.external_marks,
                        sr.external_status,
                        sr.internal_marks,
                        sr.total_marks,
                        sr.credits,
                        sr.grade_point,
                        sr.result_status,
                        NULL AS mapped_subject_code,
                        NULL AS mapped_subject_name,
                        NULL AS mapped_subject_type
                    FROM subject_results sr
                    JOIN semesters sem ON sem.semester_id = sr.semester_id
                    WHERE sr.student_id = %s
                    ORDER BY sem.semester_id, sr.subject_slot
                """, (student_id,))
            subject_rows = cursor.fetchall()

            cursor.execute("""
                SELECT
                    semester_id,
                    COUNT(*) AS total_subjects,
                    SUM(CASE WHEN result_status = 'PASS' THEN 1 ELSE 0 END) AS passed_subjects,
                    SUM(CASE WHEN result_status <> 'PASS' THEN 1 ELSE 0 END) AS failed_subjects,
                    ROUND(
                        100.0 * SUM(CASE WHEN result_status = 'PASS' THEN 1 ELSE 0 END)
                        / NULLIF(COUNT(*), 0), 2
                    ) AS subject_pass_percentage,
                    ROUND(SUM(CASE WHEN result_status = 'PASS' THEN credits ELSE 0 END), 2) AS passed_credits
                FROM subject_results
                WHERE student_id = %s
                GROUP BY semester_id
            """, (student_id,))
            subject_stats = {
                int(row["semester_id"]): row for row in cursor.fetchall()
            }

        subjects_by_semester = {}
        for row in subject_rows:
            sid = int(row["semester_id"])
            subjects_by_semester.setdefault(sid, []).append(row)

        # Attach subject-level details to the corresponding SGPA semester.
        for row in results:
            sid = int(row["semester_id"])
            stats = subject_stats.get(sid)
            row["subjects"] = subjects_by_semester.get(sid, [])
            if stats:
                row["total_subjects"] = int(stats["total_subjects"] or 0)
                row["passed_subjects"] = int(stats["passed_subjects"] or 0)
                row["failed_subjects"] = int(stats["failed_subjects"] or 0)
                row["subject_pass_percentage"] = (
                    float(stats["subject_pass_percentage"])
                    if stats["subject_pass_percentage"] is not None else None
                )
                row["passed_credits"] = (
                    float(stats["passed_credits"])
                    if stats["passed_credits"] is not None else 0.0
                )
                row["semester_pass_status"] = (
                    "PASS" if row["failed_subjects"] == 0 else "NOT PASSED"
                )
            else:
                row["total_subjects"] = 0
                row["passed_subjects"] = 0
                row["failed_subjects"] = 0
                row["subject_pass_percentage"] = None
                row["passed_credits"] = None
                row["semester_pass_status"] = "SUBJECT DETAILS UNAVAILABLE"

            row["sgpa"] = float(row["sgpa"]) if row["sgpa"] is not None else None

        valid_sgpas = [r["sgpa"] for r in results if r["sgpa"] is not None]
        average_sgpa = round(sum(valid_sgpas) / len(valid_sgpas), 3) if valid_sgpas else None

        total_subjects = sum(r["total_subjects"] for r in results)
        total_passed = sum(r["passed_subjects"] for r in results)
        total_failed = sum(r["failed_subjects"] for r in results)
        overall_subject_pass_percentage = (
            round(total_passed * 100 / total_subjects, 2)
            if total_subjects else None
        )
        semesters_passed = sum(
            1 for r in results
            if r["total_subjects"] > 0 and r["failed_subjects"] == 0
        )

        # Chart.js receives only this logged-in student's own semester records.
        chart_labels = [r["semester_code"] for r in results]
        sgpa_values = [r["sgpa"] for r in results]
        pass_rate_values = [
            r["subject_pass_percentage"] for r in results
        ]

        return render_template(
            "student_portal.html",
            student=student,
            results=results,
            average_sgpa=average_sgpa,
            department_names=DEPARTMENTS,
            subject_table_available=subject_table_available,
            subject_catalogue_available=subject_catalogue_available,
            total_subjects=total_subjects,
            total_passed=total_passed,
            total_failed=total_failed,
            overall_subject_pass_percentage=overall_subject_pass_percentage,
            semesters_passed=semesters_passed,
            chart_labels=chart_labels,
            sgpa_values=sgpa_values,
            pass_rate_values=pass_rate_values
        )
    finally:
        cursor.close()
        db.close()


@app.route("/admin/users", methods=["GET", "POST"])
@roles_required("admin")
def manage_users():
    message = None
    error = None

    db = get_connection()
    cursor = db.cursor(dictionary=True)
    try:
        if request.method == "POST":
            entered_username = request.form.get("username", "").strip()
            entered_password = request.form.get("password", "")
            role = request.form.get("role", "").strip().lower()
            branch = request.form.get("branch", "").strip().upper() or None

            # Student accounts are created by the public self-registration form.
            if role not in ("admin", "faculty"):
                error = "Students should use the public Student Registration page."
            elif len(entered_username) < 3 or len(entered_username) > 80:
                error = "Username must contain 3 to 80 characters."
            elif len(entered_password) < 8:
                error = "Password must contain at least 8 characters."
            elif role == "faculty" and branch not in DEPARTMENTS:
                error = "Select a valid department for faculty."

            if not error:
                password_hash = generate_password_hash(entered_password)
                try:
                    if role == "faculty":
                        cursor.execute("""
                            INSERT INTO users
                                (username, password_hash, role, branch, is_active, registration_status)
                            VALUES (%s, %s, 'faculty', %s, 1, 'approved')
                        """, (entered_username, password_hash, branch))
                    else:
                        cursor.execute("""
                            INSERT INTO users
                                (username, password_hash, role, is_active, registration_status)
                            VALUES (%s, %s, 'admin', 1, 'approved')
                        """, (entered_username, password_hash))

                    db.commit()
                    message = f"{role.title()} account created successfully."
                except mysql.connector.IntegrityError:
                    db.rollback()
                    error = "That username is already in use. Choose another username."
                except mysql.connector.Error:
                    db.rollback()
                    app.logger.exception("Admin/Faculty account creation failed")
                    error = "The account could not be created because of a database error."

        cursor.execute("""
            SELECT
                u.user_id,
                u.username,
                u.role,
                u.branch,
                u.is_active,
                u.created_at,
                u.email,
                s.regdno,
                s.student_name
            FROM users u
            LEFT JOIN students s ON s.student_id = u.student_id
            ORDER BY u.created_at DESC
        """)
        users = cursor.fetchall()

        return render_template(
            "admin_users.html",
            users=users,
            departments=DEPARTMENTS,
            message=message,
            error=error
        )
    finally:
        cursor.close()
        db.close()


@app.post("/admin/users/<int:user_id>/toggle")
@roles_required("admin")
def toggle_user(user_id):
    if user_id == session.get("user_id"):
        flash("You cannot disable your own account.", "error")
        return redirect(url_for("manage_users"))

    db = get_connection()
    cursor = db.cursor()
    try:
        cursor.execute("""
            UPDATE users
            SET is_active = IF(is_active = 1, 0, 1),
                registration_status = 'approved'
            WHERE user_id = %s
        """, (user_id,))
        db.commit()
        if cursor.rowcount == 1:
            flash("Account status updated.", "success")
        else:
            flash("Account not found.", "error")
    except mysql.connector.Error:
        db.rollback()
        app.logger.exception("Account status update failed")
        flash("Account status could not be updated.", "error")
    finally:
        cursor.close()
        db.close()

    return redirect(url_for("manage_users"))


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


@app.context_processor
def inject_user_context():
    return {"current_user": session}


# MAIN DASHBOARD AND ANALYSIS
@app.route("/", methods=["GET", "POST"])
def dashboard():
    # Public welcome page for visitors; authenticated users continue to their portal.
    if not session.get("user_id"):
        return render_template("landing.html")

    role = session.get("role")
    if role == "student":
        return redirect(url_for("my_results"))
    view = request.args.get("view", "dashboard")
    branch = request.args.get("branch", "").strip()
    semester = request.args.get("semester", "").strip()
    if role == "faculty":
        branch = session.get("branch") or ""
        if view == "overall_ranking":
            return redirect(url_for("dashboard", view="branch_ranking"))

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
        if role == "faculty":
            cursor.execute("SELECT COUNT(*) AS total FROM students WHERE branch=%s", (branch,))
        else:
            cursor.execute("SELECT COUNT(*) AS total FROM students")
        total_students = cursor.fetchone()["total"]

        cursor.execute("SELECT COUNT(*) AS total FROM semesters")
        total_semesters = cursor.fetchone()["total"]

        if role == "faculty":
            cursor.execute("SELECT COUNT(*) AS total FROM semester_results sr JOIN students st ON st.student_id=sr.student_id WHERE st.branch=%s", (branch,))
        else:
            cursor.execute("SELECT COUNT(*) AS total FROM semester_results")
        total_results = cursor.fetchone()["total"]

        if role == "faculty":
            cursor.execute("SELECT COUNT(DISTINCT branch) AS total FROM students WHERE branch=%s", (branch,))
        else:
            cursor.execute("""
                SELECT COUNT(DISTINCT branch) AS total
                FROM students WHERE branch IS NOT NULL AND branch != 'Unknown'
            """)
        total_branches = cursor.fetchone()["total"]


        # 2. GET DEPARTMENTS
        if role == "faculty":
            cursor.execute("SELECT DISTINCT branch FROM students WHERE branch=%s ORDER BY branch", (branch,))
        else:
            cursor.execute("""
                SELECT DISTINCT branch FROM students
                WHERE branch IS NOT NULL AND branch != 'Unknown' ORDER BY branch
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
                  AND (%s IS NULL OR st.branch = %s)
                  AND sr.sgpa = (
                      SELECT MAX(sr2.sgpa)
                      FROM semester_results sr2
                      JOIN students st2 ON st2.student_id=sr2.student_id
                      WHERE sr2.semester_id = %s
                        AND sr2.sgpa IS NOT NULL
                        AND (%s IS NULL OR st2.branch = %s)
                  )
                ORDER BY st.regdno
            """, (semester, branch if role == "faculty" else None, branch if role == "faculty" else None,
                  semester, branch if role == "faculty" else None, branch if role == "faculty" else None))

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
                  AND (%s IS NULL OR st.branch = %s)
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
            """, (semester, branch if role == "faculty" else None, branch if role == "faculty" else None))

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
@login_required
def export_report(report_type):
    if session.get("role") == "student":
        abort(403)
    semester = request.args.get("semester", "").strip()
    branch = request.args.get("branch", "").strip()
    if session.get("role") == "faculty":
        branch = session.get("branch") or ""
        if report_type == "overall_ranking":
            abort(403)
    db = get_connection()
    cursor = db.cursor(dictionary=True)
    try:
        if report_type == "semester_toppers":
            if not semester: abort(400, "Select a semester first.")
            cursor.execute("""SELECT sem.semester_code, st.student_name, st.regdno, st.branch, sr.sgpa
                FROM semester_results sr JOIN students st ON sr.student_id=st.student_id
                JOIN semesters sem ON sr.semester_id=sem.semester_id
                WHERE sr.semester_id=%s AND sr.sgpa IS NOT NULL
                  AND (%s IS NULL OR st.branch=%s) AND sr.sgpa=(
                    SELECT MAX(s2.sgpa) FROM semester_results s2 JOIN students sx ON sx.student_id=s2.student_id
                    WHERE s2.semester_id=%s AND s2.sgpa IS NOT NULL AND (%s IS NULL OR sx.branch=%s))
                ORDER BY st.regdno""", (semester, branch if session.get("role")=="faculty" else None,
                    branch if session.get("role")=="faculty" else None, semester,
                    branch if session.get("role")=="faculty" else None, branch if session.get("role")=="faculty" else None))
            data=cursor.fetchall(); headers=["Semester","Student Name","Register Number","Department","SGPA"]
            rows=[[r["semester_code"],r["student_name"],r["regdno"],DEPARTMENTS.get(r["branch"],r["branch"]),float(r["sgpa"])] for r in data]
            title="Semester-wise College Toppers"
        elif report_type == "branch_toppers":
            if not semester: abort(400, "Select a semester first.")
            cursor.execute("""SELECT sem.semester_code, st.branch, st.student_name, st.regdno, sr.sgpa
                FROM semester_results sr JOIN students st ON sr.student_id=st.student_id
                JOIN semesters sem ON sr.semester_id=sem.semester_id
                WHERE sr.semester_id=%s AND (%s IS NULL OR st.branch=%s) AND sr.sgpa IS NOT NULL AND sr.sgpa=(
                    SELECT MAX(s2.sgpa) FROM semester_results s2 JOIN students st2 ON s2.student_id=st2.student_id
                    WHERE st2.branch=st.branch AND s2.semester_id=sr.semester_id AND s2.sgpa IS NOT NULL)
                ORDER BY st.branch,st.regdno""", (semester, branch if session.get("role")=="faculty" else None,
                    branch if session.get("role")=="faculty" else None))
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
# Gemini handles language and reasoning; allow-listed Python tools retrieve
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
    },
    {
        "type": "function",
        "name": "get_department_comparison",
        "description": "Compare departments for one semester using verified subject-level records. Returns student pass percentage (students with subject records who passed every credit-bearing subject), subject pass percentage, assessed-student counts, pass counts, failed subject-result records and average recorded SGPA. GP greater than 0 is PASS; GP equal to 0 is NOT PASSED. Only subjects with credits greater than 0 are counted. Use branch='ALL' for a college-wide department comparison or a department code/name for one department.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "semester_code": {"type": "string", "enum": ["1-1", "1-2", "2-1", "2-2", "3-1", "3-2"]},
                "branch": {"type": "string", "description": "Department code/name or ALL"}
            },
            "required": ["semester_code", "branch"],
            "additionalProperties": False
        }
    },
    {
        "type": "function",
        "name": "get_department_pass_trend",
        "description": "Get semester-by-semester student and subject pass percentages from subject_results. Student pass means passing every credit-bearing subject in that semester. GP greater than 0 is PASS; GP equal to 0 is NOT PASSED. Only credits greater than 0 are counted. Use branch='ALL' for all departments or a department code/name for one department.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"branch": {"type": "string", "description": "Department code/name or ALL"}},
            "required": ["branch"],
            "additionalProperties": False
        }
    }
]


# CONVERT THE EXISTING ALLOW-LISTED TOOLS TO GEMINI FUNCTION DECLARATIONS
GEMINI_FUNCTION_DECLARATIONS = [
    types.FunctionDeclaration(
        name=tool["name"],
        description=tool["description"],
        parameters_json_schema={
            key: value for key, value in tool["parameters"].items()
            if key != "additionalProperties"
        }
    )
    for tool in CHAT_TOOLS
]

GEMINI_TOOLS = [
    types.Tool(function_declarations=GEMINI_FUNCTION_DECLARATIONS)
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
    """Execute read-only tools while enforcing the signed-in user's data scope."""
    role = session.get("role")
    user_branch = session.get("branch")
    if role == "student":
        if name != "lookup_student":
            return {"error": "Student accounts can ask the chatbot about their own academic record only."}
        db_check = get_connection()
        cur_check = db_check.cursor(dictionary=True)
        try:
            cur_check.execute("SELECT regdno FROM students WHERE student_id=%s", (session.get("student_id"),))
            linked = cur_check.fetchone()
            if not linked:
                return {"error": "Your account is not linked to a student record."}
            args = dict(args)
            args["regdno"] = linked["regdno"]
        finally:
            cur_check.close()
            db_check.close()
    if role == "faculty":
        if name == "get_overall_ranking":
            name = "get_branch_ranking"
            args = dict(args, branch=user_branch)
        elif name in ("get_branch_ranking", "get_branch_statistics",
                      "get_department_comparison", "get_department_pass_trend"):
            args = dict(args, branch=user_branch)
        elif name == "lookup_student":
            # The branch check is performed after the student lookup below.
            pass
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
            if role == "faculty" and student.get("branch") != user_branch:
                return {"error": "You can only view students in your assigned department."}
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
                  AND (%s IS NULL OR st.branch=%s)
                  AND sr.sgpa IS NOT NULL
                  AND sr.sgpa = (
                    SELECT MAX(sr2.sgpa)
                    FROM semester_results sr2
                    JOIN students st2 ON st2.student_id=sr2.student_id
                    JOIN semesters sem2 ON sem2.semester_id = sr2.semester_id
                    WHERE sem2.semester_code = %s AND sr2.sgpa IS NOT NULL
                      AND (%s IS NULL OR st2.branch=%s)
                  )
                ORDER BY st.regdno
            """, (code, user_branch if role == "faculty" else None,
                  user_branch if role == "faculty" else None, code,
                  user_branch if role == "faculty" else None,
                  user_branch if role == "faculty" else None))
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
                  AND (%s IS NULL OR st.branch=%s)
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
            """, (code, user_branch if role == "faculty" else None,
                  user_branch if role == "faculty" else None,))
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
            if role == "faculty":
                return {"error": "Semester-wide college statistics are restricted to administrators."}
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

        if name == "get_department_comparison":
            code = str(args.get("semester_code", "")).strip()
            branch = _normalise_branch(args.get("branch", "ALL"))
            if code not in ("1-1", "1-2", "2-1", "2-2", "3-1", "3-2"):
                return {"error": "Choose a valid semester: 1-1, 1-2, 2-1, 2-2, 3-1 or 3-2."}
            if branch != "ALL" and branch not in DEPARTMENTS:
                return {"error": "Unknown department. Use a valid department or ALL."}

            branch_filter = "" if branch == "ALL" else "AND st.branch = %s"
            params = [code] if branch == "ALL" else [code, branch]
            cursor.execute(f"""
                SELECT
                    st.branch AS branch_code,
                    COUNT(*) AS students_assessed,
                    SUM(CASE WHEN ss.subjects_failed = 0 THEN 1 ELSE 0 END) AS students_passed,
                    SUM(CASE WHEN ss.subjects_failed > 0 THEN 1 ELSE 0 END) AS students_not_passed,
                    SUM(ss.subject_records) AS subject_records,
                    SUM(ss.subjects_passed) AS subjects_passed,
                    SUM(ss.subjects_failed) AS subjects_failed,
                    ROUND(100.0 * SUM(CASE WHEN ss.subjects_failed = 0 THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS student_pass_percentage,
                    ROUND(100.0 * SUM(ss.subjects_passed) / NULLIF(SUM(ss.subject_records), 0), 2) AS subject_pass_percentage,
                    ROUND(AVG(sr.sgpa), 3) AS average_sgpa
                FROM (
                    SELECT student_id, semester_id,
                           COUNT(*) AS subject_records,
                           SUM(CASE WHEN result_status = 'PASS' THEN 1 ELSE 0 END) AS subjects_passed,
                           SUM(CASE WHEN result_status = 'NOT_PASSED' THEN 1 ELSE 0 END) AS subjects_failed
                    FROM subject_results
                    WHERE credits > 0
                    GROUP BY student_id, semester_id
                ) AS ss
                JOIN students st ON st.student_id = ss.student_id
                JOIN semesters sem ON sem.semester_id = ss.semester_id
                LEFT JOIN semester_results sr
                    ON sr.student_id = ss.student_id AND sr.semester_id = ss.semester_id
                WHERE sem.semester_code = %s {branch_filter}
                GROUP BY st.branch
                ORDER BY student_pass_percentage DESC, subject_pass_percentage DESC, st.branch
            """, tuple(params))
            rows = cursor.fetchall()
            for row in rows:
                row["department"] = DEPARTMENTS.get(row["branch_code"], row["branch_code"] or "Unknown department")
                for key in ("students_assessed", "students_passed", "students_not_passed",
                            "subject_records", "subjects_passed", "subjects_failed"):
                    row[key] = int(row[key] or 0)
                for key in ("student_pass_percentage", "subject_pass_percentage", "average_sgpa"):
                    row[key] = float(row[key]) if row[key] is not None else None
            return {
                "semester": code,
                "scope": branch,
                "statistics": rows,
                "pass_rule": "GP > 0 = PASS; GP = 0 = NOT PASSED; only credit-bearing subjects (credits > 0) are counted.",
                "student_pass_definition": "A student passes the semester only when every counted credit-bearing subject has GP > 0.",
                "note": "Average SGPA is the average of recorded semester SGPAs, not official credit-weighted CGPA."
            }

        if name == "get_department_pass_trend":
            branch = _normalise_branch(args.get("branch", "ALL"))
            if branch != "ALL" and branch not in DEPARTMENTS:
                return {"error": "Unknown department. Use a valid department or ALL."}
            branch_filter = "" if branch == "ALL" else "WHERE st.branch = %s"
            params = () if branch == "ALL" else (branch,)
            cursor.execute(f"""
                SELECT
                    sem.semester_code,
                    st.branch AS branch_code,
                    COUNT(*) AS students_assessed,
                    SUM(CASE WHEN ss.subjects_failed = 0 THEN 1 ELSE 0 END) AS students_passed,
                    SUM(ss.subject_records) AS subject_records,
                    SUM(ss.subjects_passed) AS subjects_passed,
                    SUM(ss.subjects_failed) AS subjects_failed,
                    ROUND(100.0 * SUM(CASE WHEN ss.subjects_failed = 0 THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS student_pass_percentage,
                    ROUND(100.0 * SUM(ss.subjects_passed) / NULLIF(SUM(ss.subject_records), 0), 2) AS subject_pass_percentage
                FROM (
                    SELECT student_id, semester_id,
                           COUNT(*) AS subject_records,
                           SUM(CASE WHEN result_status = 'PASS' THEN 1 ELSE 0 END) AS subjects_passed,
                           SUM(CASE WHEN result_status = 'NOT_PASSED' THEN 1 ELSE 0 END) AS subjects_failed
                    FROM subject_results
                    WHERE credits > 0
                    GROUP BY student_id, semester_id
                ) AS ss
                JOIN students st ON st.student_id = ss.student_id
                JOIN semesters sem ON sem.semester_id = ss.semester_id
                {branch_filter}
                GROUP BY sem.semester_id, sem.semester_code, st.branch
                ORDER BY sem.semester_id, st.branch
            """, params)
            rows = cursor.fetchall()
            for row in rows:
                row["department"] = DEPARTMENTS.get(row["branch_code"], row["branch_code"] or "Unknown department")
                for key in ("students_assessed", "students_passed", "subject_records", "subjects_passed", "subjects_failed"):
                    row[key] = int(row[key] or 0)
                for key in ("student_pass_percentage", "subject_pass_percentage"):
                    row[key] = float(row[key]) if row[key] is not None else None
            return {
                "scope": branch,
                "trend": rows,
                "pass_rule": "GP > 0 = PASS; GP = 0 = NOT PASSED; only credit-bearing subjects (credits > 0) are counted."
            }

        return {"error": "Tool not available."}

    except Exception:
        app.logger.exception("College database tool failed: %s", name)
        return {"error": "The college database query failed. Check the Flask terminal."}
    finally:
        if cursor is not None:
            cursor.close()
        if db is not None and db.is_connected():
            db.close()


def _build_vidyai_charts(tool_outputs):
    """Build safe Chart.js payloads from verified database-tool output."""
    charts = []
    for tool_name, result in tool_outputs:
        if not isinstance(result, dict) or result.get("error"):
            continue
        if tool_name == "get_department_comparison":
            rows = result.get("statistics", [])
            if not rows:
                continue
            charts.append({
                "type": "bar",
                "title": f"Department pass percentage — Semester {result.get('semester', '')}",
                "labels": [row.get("department", row.get("branch_code", "Unknown")) for row in rows],
                "datasets": [
                    {"label": "Student pass %", "data": [row.get("student_pass_percentage") or 0 for row in rows], "backgroundColor": "#2457a7"},
                    {"label": "Subject pass %", "data": [row.get("subject_pass_percentage") or 0 for row in rows], "backgroundColor": "#d7b45a"}
                ],
                "max": 100,
                "note": "Student pass % = assessed students passing every counted subject. Subject pass % = passed credit-bearing subject-result records / all counted credit-bearing subject-result records."
            })
        elif tool_name == "get_department_pass_trend":
            rows = result.get("trend", [])
            if not rows:
                continue
            if result.get("scope") == "ALL":
                # Aggregate raw counts by semester before calculating college-wide rates.
                # This avoids averaging department percentages with unequal department sizes.
                grouped = {}
                for row in rows:
                    code = row.get("semester_code", "")
                    bucket = grouped.setdefault(code, {
                        "students_assessed": 0,
                        "students_passed": 0,
                        "subject_records": 0,
                        "subjects_passed": 0,
                    })
                    for key in bucket:
                        bucket[key] += int(row.get(key) or 0)
                labels = list(grouped.keys())
                student_rates = []
                subject_rates = []
                for code in labels:
                    bucket = grouped[code]
                    student_rates.append(round(100 * bucket["students_passed"] / bucket["students_assessed"], 2) if bucket["students_assessed"] else 0)
                    subject_rates.append(round(100 * bucket["subjects_passed"] / bucket["subject_records"], 2) if bucket["subject_records"] else 0)
                charts.append({
                    "type": "line",
                    "title": "College-wide semester pass-rate trend",
                    "labels": labels,
                    "datasets": [
                        {"label": "Student pass %", "data": student_rates, "borderColor": "#2457a7", "backgroundColor": "rgba(36,87,167,.12)", "tension": .3},
                        {"label": "Subject pass %", "data": subject_rates, "borderColor": "#b78b28", "backgroundColor": "rgba(215,180,90,.12)", "tension": .3}
                    ],
                    "max": 100,
                    "note": "College-wide rates are calculated from summed student and subject counts per semester, not by averaging department percentages."
                })
            else:
                department = rows[0].get("department", result.get("scope", "Department"))
                charts.append({
                    "type": "line",
                    "title": f"Semester pass-rate trend — {department}",
                    "labels": [r.get("semester_code", "") for r in rows],
                    "datasets": [
                        {"label": "Student pass %", "data": [r.get("student_pass_percentage") or 0 for r in rows], "borderColor": "#2457a7", "backgroundColor": "rgba(36,87,167,.12)", "tension": .3},
                        {"label": "Subject pass %", "data": [r.get("subject_pass_percentage") or 0 for r in rows], "borderColor": "#b78b28", "backgroundColor": "rgba(215,180,90,.12)", "tension": .3}
                    ],
                    "max": 100,
                    "note": "Student pass % uses assessed students; subject pass % uses credit-bearing subject-result records."
                })
    return charts


@app.route("/api/chat", methods=["POST"])
@login_required
def ai_chat():
    payload = request.get_json(silent=True) or {}
    question = str(payload.get("message", "")).strip()

    if not question:
        return {"error": "Please enter a question."}, 400
    if len(question) > 1000:
        return {"error": "Please keep your question under 1,000 characters."}, 400

    system_instruction = """
You are the VidyAI College Result Analysis Assistant.
You can answer general questions using your general knowledge.
For questions about this college's actual students, marks, SGPA, CGPA,
semester results, toppers, rankings, branch statistics, or college result data,
you MUST call the relevant read-only database function. Never guess or invent
college records. Base college-specific facts and numbers only on tool output.
If a database tool returns no record or an error, say so clearly.
For department comparison or pass-rate questions, use get_department_comparison;
for semester-by-semester pass trends, use get_department_pass_trend.
For subject analytics, count only rows whose subject credits are greater than 0.
The source CSV has numbered subject slots but no subject names/codes; never invent
or present a slot number as an actual subject name.
The official rule configured for this application is: GP > 0 means PASS and
GP = 0 means NOT PASSED (including failed, absent or not qualified).
Student pass percentage means students who passed every counted subject divided
by students with at least one credit-bearing subject-result record in that semester
(including recorded absent/not-qualified results). Subject pass percentage means
passed subject-result records divided by all counted credit-bearing subject-result
records. Explain the two
percentages separately and never mix their denominators.
Overall and branch rankings use a provisional simple average of recorded
semester SGPAs: R23 students require six semesters and L24 students four.
This is NOT official credit-weighted CGPA. Never call average SGPA official CGPA.
Never generate SQL, request database credentials, or attempt to change records.
Keep answers friendly, accurate, and concise.
"""
    if session.get("role") == "student":
        system_instruction += "\nThe signed-in user is a student. General-knowledge questions are allowed. For college-specific questions, answer only about that student's own record via lookup_student; do not disclose other students or college-wide rankings."
    elif session.get("role") == "faculty":
        system_instruction += "\nThe signed-in user is faculty. College-data tools are restricted to the faculty member's assigned department. Do not disclose other departments' records."

    # Accept only short user/assistant text history from this chat widget.
    history = payload.get("history", [])
    if not isinstance(history, list):
        history = []

    contents = []
    for item in history[-10:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = str(item.get("content", "")).strip()
        if role in ("user", "assistant") and content and len(content) <= 1000:
            contents.append(
                types.Content(
                    role="user" if role == "user" else "model",
                    parts=[types.Part.from_text(text=content)]
                )
            )

    # Add the current question as the newest user turn.
    contents.append(
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=question)]
        )
    )

    tool_outputs = []
    try:
        # Bounded manual function-calling loop. Only our fixed read-only
        # database tools can be requested by Gemini.
        for _ in range(4):
            response = gemini_client.models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    tools=GEMINI_TOOLS,
                    temperature=0.2,
                    max_output_tokens=500,
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(
                        disable=True
                    )
                )
            )

            if not response.candidates:
                return {"error": "Gemini did not return a response. Please try again."}, 502

            model_content = response.candidates[0].content
            if not model_content or not model_content.parts:
                return {"error": "Gemini returned an empty response."}, 502

            function_calls = [
                part.function_call
                for part in model_content.parts
                if getattr(part, "function_call", None) is not None
            ]

            # No tool call means Gemini has produced its final answer.
            if not function_calls:
                answer = (response.text or "").strip()
                if not answer:
                    return {"error": "The AI returned an empty response. Please try again."}, 502
                return {"reply": answer, "charts": _build_vidyai_charts(tool_outputs)}, 200

            # Preserve the complete model turn, including Gemini metadata.
            contents.append(model_content)

            # Execute each requested function through the existing allow-list.
            function_response_parts = []
            for function_call in function_calls:
                tool_name = function_call.name
                arguments = dict(function_call.args or {})

                result_data = _run_college_tool(tool_name, arguments)
                if tool_name in ("get_department_comparison", "get_department_pass_trend"):
                    tool_outputs.append((tool_name, result_data))
                function_response_parts.append(
                    types.Part.from_function_response(
                        name=tool_name,
                        response={"result": result_data}
                    )
                )

            # Gemini function results are returned as a user turn.
            contents.append(
                types.Content(
                    role="user",
                    parts=function_response_parts
                )
            )

        return {
            "error": "The assistant reached its database-tool limit. Please make the question more specific."
        }, 502

    except Exception as e:
        app.logger.exception("VidyAI Gemini chat request failed")
        error_name = type(e).__name__

        if error_name in ("ClientError", "ServerError"):
            message = (
                "Gemini API returned an error. Check your API key, model name, "
                "API availability, and quota in Google AI Studio."
            )
        elif error_name in ("APIError", "AuthenticationError"):
            message = "Gemini rejected the request. Check the API key and Gemini API access."
        else:
            message = f"Gemini request failed ({error_name}). Check the Flask terminal."

        return {"error": message, "error_type": error_name}, 502


# Ensure API failures return JSON, not Flask's default HTML error page.
@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    if request.path.startswith("/api/"):
        return {"error": "Your session token expired. Refresh the page and try again."}, 400
    return render_template("error.html", message="Your form session expired. Refresh the page and try again."), 400


@app.errorhandler(403)
def handle_forbidden(error):
    if request.path.startswith("/api/"):
        return {"error": "You do not have permission to access this resource."}, 403
    return render_template("error.html", message="You do not have permission to access this page."), 403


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
@login_required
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
        if session.get("role") == "student" and student["student_id"] != session.get("student_id"):
            abort(403)
        if session.get("role") == "faculty" and student["branch"] != session.get("branch"):
            abort(403)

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
@roles_required("admin", "faculty")
def search_student():

    regdno = request.args.get("regdno", "").strip()

    if not regdno:
        return redirect(url_for("dashboard"))

    return redirect(
        url_for("student_details", regdno=regdno)
    )



# ADMIN SUBJECT SLOT MAPPING
# This page only updates subject_catalogue mapping fields. It does not change
# students, semester_results, or subject_results.
@app.route("/admin/subject-mapping", methods=["GET", "POST"])
@roles_required("admin")
def admin_subject_mapping():
    branch = request.values.get("branch", "AIT").strip().upper()
    semester = request.values.get("semester", "1-1").strip()
    valid_semesters = ("1-1", "1-2", "2-1", "2-2", "3-1", "3-2")

    error = None
    message = None
    subjects = []
    table_available = False

    if branch not in DEPARTMENTS:
        error = "Please select a valid department."
        branch = "AIT"
    if semester not in valid_semesters:
        error = "Please select a valid semester."
        semester = "1-1"

    db = get_connection()
    cursor = db.cursor(dictionary=True)
    try:
        cursor.execute("SHOW TABLES LIKE 'subject_catalogue'")
        table_available = cursor.fetchone() is not None

        if not table_available:
            error = (
                "The subject_catalogue table was not found. "
                "Run the subject catalogue importer with --apply first."
            )
        else:
            if request.method == "POST" and not error:
                cursor.execute("""
                    SELECT subject_catalogue_id
                    FROM subject_catalogue
                    WHERE branch_code = %s AND semester_code = %s
                    ORDER BY sequence_in_syllabus, subject_catalogue_id
                """, (branch, semester))
                catalogue_rows = cursor.fetchall()

                proposed = []
                seen_slots = {}
                for item in catalogue_rows:
                    subject_id = int(item["subject_catalogue_id"])
                    raw_slot = request.form.get(f"slot_{subject_id}", "").strip()
                    is_verified = request.form.get(f"verified_{subject_id}") == "1"
                    note = request.form.get(f"note_{subject_id}", "").strip()
                    if len(note) > 500:
                        error = "Mapping notes must be 500 characters or fewer."
                        break

                    slot = None
                    if raw_slot:
                        try:
                            slot = int(raw_slot)
                        except ValueError:
                            error = "Each subject slot must be a number from 1 to 12."
                            break
                        if slot < 1 or slot > 12:
                            error = "Each subject slot must be between 1 and 12."
                            break
                    elif is_verified:
                        error = "A subject cannot be verified until a result slot is assigned."
                        break

                    if slot is not None:
                        if slot in seen_slots:
                            error = (
                                f"Result slot {slot} is assigned more than once. "
                                "Each slot can be assigned to only one subject per department and semester."
                            )
                            break
                        seen_slots[slot] = subject_id

                    proposed.append((slot, 1 if (slot is not None and is_verified) else 0,
                                     note or None, subject_id))

                if not error:
                    for slot, verified, note, subject_id in proposed:
                        cursor.execute("""
                            UPDATE subject_catalogue
                            SET subject_slot = %s,
                                slot_mapping_verified = %s,
                                slot_mapping_note = %s
                            WHERE subject_catalogue_id = %s
                              AND branch_code = %s
                              AND semester_code = %s
                        """, (slot, verified, note, subject_id, branch, semester))
                    db.commit()
                    message = (
                        f"Saved {len(proposed)} subject mapping row(s) for "
                        f"{branch} – {semester}. Only checked rows are marked verified."
                    )

            cursor.execute("""
                SELECT
                    subject_catalogue_id,
                    branch_code,
                    branch_name,
                    semester_code,
                    sequence_in_syllabus,
                    subject_code,
                    subject_name,
                    subject_type,
                    subject_slot,
                    slot_mapping_verified,
                    slot_mapping_note,
                    transcription_notes,
                    catalogue_completeness
                FROM subject_catalogue
                WHERE branch_code = %s AND semester_code = %s
                ORDER BY sequence_in_syllabus, subject_catalogue_id
            """, (branch, semester))
            subjects = cursor.fetchall()

    except mysql.connector.Error:
        db.rollback()
        app.logger.exception("Admin subject-slot mapping page failed")
        error = "Subject mapping could not be loaded or saved because of a database error."
    finally:
        cursor.close()
        db.close()

    total_count = len(subjects)
    assigned_count = sum(1 for row in subjects if row.get("subject_slot") is not None)
    verified_count = sum(1 for row in subjects if int(row.get("slot_mapping_verified") or 0) == 1)
    return render_template(
        "admin_subject_mapping.html",
        departments=DEPARTMENTS,
        semesters=valid_semesters,
        selected_branch=branch,
        selected_semester=semester,
        subjects=subjects,
        total_count=total_count,
        assigned_count=assigned_count,
        verified_count=verified_count,
        pending_count=total_count - verified_count,
        table_available=table_available,
        message=message,
        error=error
    )


# RUN FLASK APPLICATION
if __name__ == "__main__":
    app.run(debug=True)


