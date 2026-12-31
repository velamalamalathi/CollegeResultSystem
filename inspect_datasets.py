
import os

files = [
    "r23s11.xlsx",
    "r23s12.xlsx",
    "r23s21.xlsx",
    "r23s22.xlsx",
    "r23s31.xlsx",
    "r23s32.xlsx"
]

for filename in files:
    path = os.path.join("datasets", filename)

    print("\nFile:", filename)

    if not os.path.exists(path):
        print("NOT FOUND")
        continue

    size = os.path.getsize(path)

    with open(path, "rb") as f:
        signature = f.read(8)

    print("File size:", size, "bytes")
    print("First bytes:", signature)

    if signature.startswith(b"PK"):
        print("Likely genuine XLSX workbook")
    else:
        print("WARNING: Not a standard XLSX file")
