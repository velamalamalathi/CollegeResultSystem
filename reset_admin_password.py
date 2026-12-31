
import os
import getpass
import mysql.connector
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash
from config import Config

load_dotenv(override=True)

username = input("Enter Admin username: ").strip()
password = getpass.getpass("Enter new Admin password: ")
confirm = getpass.getpass("Confirm new password: ")

if len(password) < 8:
    print("Password must contain at least 8 characters.")
    raise SystemExit

if password != confirm:
    print("Passwords do not match.")
    raise SystemExit

db = mysql.connector.connect(
    host=Config.DB_HOST,
    user=Config.DB_USER,
    password=Config.DB_PASSWORD,
    database=Config.DB_NAME
)

cursor = db.cursor()

try:
    password_hash = generate_password_hash(password)

    cursor.execute("""
        UPDATE users
        SET password_hash = %s,
            must_change_password = 1
        WHERE username = %s AND role = 'admin'
    """, (password_hash, username))

    if cursor.rowcount == 1:
        db.commit()
        print("Admin password reset successfully!")
        print("Log in with your new temporary password.")
        print("You will be asked to change it after login.")
    else:
        db.rollback()
        print("Admin account not found. Check the username.")

finally:
    cursor.close()
    db.close()
