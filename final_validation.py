
import pandas as pd

df = pd.read_csv("datasets/cleaned_college_results.csv")

print("\n========== FINAL VALIDATION ==========")

# 1. Total records
print("Total Records:", len(df))

# 2. Unique students
print("Unique Students:", df["regdno"].nunique())

# 3. Semester-wise records
print("\nSEMESTER-WISE RECORDS:")
print(df["semester"].value_counts().sort_index())

# 4. Branch-wise records
print("\nBRANCH-WISE RECORDS:")
print(df["branch_code"].value_counts())

# 5. Duplicate student-semester records
duplicates = df.duplicated(
    subset=["regdno", "semester"],
    keep=False
)

print("\nDUPLICATE RECORDS:", duplicates.sum())

# 6. Invalid SGPA values
invalid = df[
    df["sgpa"].notna() &
    ~df["sgpa"].between(0, 10)
]

print("INVALID SGPA RECORDS:", len(invalid))

# 7. Missing values
print("MISSING SGPA:", df["sgpa"].isna().sum())
print("MISSING BRANCH:", df["branch_code"].isna().sum())

print("\n========== VALIDATION COMPLETED ==========")
