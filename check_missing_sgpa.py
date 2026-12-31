
import pandas as pd

df = pd.read_csv(
    "datasets/cleaned_college_results.csv"
)

# Find records with missing SGPA
missing = df[df["sgpa"].isna()]

print("\n========== MISSING SGPA REPORT ==========")

print("Total Missing SGPA:", len(missing))

columns = [
    "regdno",
    "name",
    "branch_code",
    "semester",
    "sgpa"
]

print("\nMissing SGPA Student Details:")
print(missing[columns].to_string(index=False))

# Save separately for investigation
missing.to_csv(
    "datasets/missing_sgpa_records.csv",
    index=False
)

print("\nMissing records saved successfully!")

# Check SGPA range
print("\nSGPA range:")
print(df["sgpa"].describe())
