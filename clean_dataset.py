
import pandas as pd

# Load combined dataset
df = pd.read_csv(
    "datasets/combined_college_results.csv"
)

# Clean registration numbers
df["regdno"] = (
    df["regdno"].astype(str).str.strip().str.upper()
)

# Extract branch from registration number
df["branch_from_regdno"] = df["regdno"].str.extract(
    r"^[A-Z]\d{2}([A-Z]{3})"
)

# Fill missing branch codes where extraction succeeds
if "branch_code" not in df.columns:
    df["branch_code"] = pd.NA

df["branch_code"] = (
    df["branch_code"].astype("string").str.strip().str.upper()
)

df["branch_code"] = df["branch_code"].replace("", pd.NA)

df["branch_code"] = df["branch_code"].fillna(
    df["branch_from_regdno"]
)

# Data quality report
print("\n========== DATA CLEANING REPORT ==========")

print("Total Records:", len(df))
print("Unique Students:", df["regdno"].nunique())

print("\nAll Branches:")
print(sorted(df["branch_code"].dropna().unique()))

print("\nBranch-wise Records:")
print(df["branch_code"].value_counts(dropna=False))

print("\nMissing Branch Records:",
      df["branch_code"].isna().sum())

print("\nMissing SGPA Records:",
      df["sgpa"].isna().sum())

# Save cleaned dataset
df.to_csv(
    "datasets/cleaned_college_results.csv",
    index=False
)

print("\nCleaned dataset saved successfully!")
