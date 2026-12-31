from dotenv import load_dotenv
load_dotenv(override=True)

from config import Config
import mysql.connector

db = mysql.connector.connect(
    host=Config.DB_HOST,
    user=Config.DB_USER,
    password=Config.DB_PASSWORD,
    database=Config.DB_NAME
)

cursor = db.cursor()

cursor.execute("SELECT DATABASE()")
print("Connected database:", cursor.fetchone())

cursor.execute("""
    SELECT user_id, username, role, is_active
    FROM users
""")

print("\nExisting accounts:")
for row in cursor.fetchall():
    print(row)

cursor.close()
db.close()