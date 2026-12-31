
import pandas as pd

file_path = "datasets/combined_college_results.csv"

df = pd.read_csv(file_path)

df.columns = df.columns.astype(str).str.strip().str.lower()

print("\n========== DATASET SUMMARY ==========")

print("Total Records:", len(df))
print("Unique Students:", df["regdno"].nunique())

print("\nSemester Records:")
print(df["semester"].value_counts().sort_index())

print("\nTotal Columns:", len(df.columns))

print("\nColumn Names:")
for col in df.columns:
    print(col)

print("\nMissing Values:")
print(df.isnull().sum().to_string())

print("\nSEMESTER VALUES:")
print(df["semester"].value_counts(dropna=False).sort_index())

print("\nBRANCH VALUES:")
print(df["branch_code"].value_counts(dropna=False))

print("\nSAMPLE RESULT:")
print(df[["regdno", "name", "semester", "sgpa"]].head(10).to_string(index=False))

print("\n========== FINAL DATA CHECK ==========")

print("\nSEMESTER-WISE RECORDS:")
print(df["semester"].value_counts().sort_index())

print("\nBRANCH-WISE STUDENTS:")
print(
    df.groupby("branch_code")["regdno"]
    .nunique()
)

print("\nUNIQUE STUDENTS:")
print(df["regdno"].nunique())

print("\nDUPLICATE STUDENT-SEMESTER RECORDS:")
print(df.duplicated(["regdno", "semester"]).sum())

print("\nSGPA SUMMARY:")
print(df["sgpa"].describe())

print("\n========== DATA QUALITY CHECK ==========")

# Check missing branch codes
branch = df["branch_code"].astype("string").str.strip()
branch = branch.replace("", pd.NA)

print("\nMissing branch records:", branch.isna().sum())
print(
    "Unique students with missing branch:",
    df.loc[branch.isna(), "regdno"].nunique()
)

print("\nBranch-wise record counts:")
print(branch.value_counts(dropna=False))

# Check missing SGPA
print("\nMissing SGPA records:", df["sgpa"].isna().sum())

print("\nRecords with missing SGPA:")
print(
    df.loc[
        df["sgpa"].isna(),
        ["regdno", "name", "semester", "branch_code"]
    ].to_string(index=False)
)

# Check student branch consistency
print("\nStudents associated with multiple branches:")
branch_check = df.assign(branch_clean=branch).groupby(
    "regdno"
)["branch_clean"].nunique()

print((branch_check > 1).sum())

print("\n========== BRANCH RECOVERY CHECK ==========")

# Extract branch code from registration number
df["branch_from_regdno"] = (
    df["regdno"]
    .astype(str)
    .str.upper()
    .str.extract(r"^Y\d{2}([A-Z]{3})")[0]
)

# Normalize existing branch codes
df["branch_clean"] = (
    df["branch_code"]
    .astype("string")
    .str.strip()
    .replace("", pd.NA)
)

# Check missing branch records
missing = df["branch_clean"].isna()

print("\nMissing branch records:", missing.sum())

print("\nPossible recovered branches:")
print(
    df.loc[missing, "branch_from_regdno"]
    .value_counts(dropna=False)
)

# Check records where extracted and existing branch differ
conflicts = (
    df["branch_clean"].notna()
    & df["branch_from_regdno"].notna()
    & (df["branch_clean"] != df["branch_from_regdno"])
)

print("\nBranch conflicts:", conflicts.sum())

# Check missing or invalid extracted codes
print(
    "\nMissing extracted branch codes:",
    df.loc[missing, "branch_from_regdno"].isna().sum()
)


import pandas as pd

df = pd.read_csv("datasets/combined_college_results.csv")

df["regdno"] = df["regdno"].astype(str).str.strip().str.upper()

# Extract branch code automatically
df["branch_from_regdno"] = df["regdno"].str.extract(
    r"^Y\d{2}([A-Z]{3})"
)

print("\nALL BRANCHES FOUND:")
print(sorted(df["branch_from_regdno"].dropna().unique()))

print("\nBRANCH-WISE STUDENT COUNTS:")
print(df.groupby("branch_from_regdno")["regdno"].nunique().sort_values(ascending=False))

print("\nMISSING BRANCH CODES:")
print(df[df["branch_from_regdno"].isna()]["regdno"].head(30))

df["branch_from_regdno"] = df["regdno"].str.extract(
    r"^[A-Z]\d{2}([A-Z]{3})"
)
print("\n========================================")


