
import pandas as pd
import numpy as np
from sklearn.model_selection import GroupShuffleSplit
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
import joblib

# Load prepared dataset
data = pd.read_csv("datasets/ml_sgpa_training_data.csv")

features = [
    "previous_2_sgpa",
    "previous_1_sgpa",
    "previous_average_sgpa",
    "sgpa_change"
]

data = data.dropna(
    subset=features + ["target_sgpa", "student_id"]
).copy()

X = data[features]
y = data["target_sgpa"]
groups = data["student_id"]

# Recreate the same student-level test split
splitter = GroupShuffleSplit(
    n_splits=1,
    test_size=0.20,
    random_state=42
)

train_idx, test_idx = next(
    splitter.split(X, y, groups)
)

test = data.iloc[test_idx]

# Simple baseline: predict using latest SGPA
baseline_predictions = test["previous_1_sgpa"].clip(0, 10)

# Load trained ML model
bundle = joblib.load("models/sgpa_predictor.joblib")
model = bundle["model"]

ml_predictions = np.clip(
    model.predict(test[features]),
    0,
    10
)

# Calculate metrics
def evaluate(name, actual, predicted):
    print(f"\n{name}")
    print("MAE:", round(mean_absolute_error(actual, predicted), 4))
    print("RMSE:", round(np.sqrt(mean_squared_error(actual, predicted)), 4))
    print("R2:", round(r2_score(actual, predicted), 4))

evaluate("Simple Baseline", test["target_sgpa"], baseline_predictions)
evaluate("Linear Regression", test["target_sgpa"], ml_predictions)

print("\nComparison completed.")
