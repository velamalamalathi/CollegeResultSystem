"""
Train and evaluate a Linear Regression baseline for next-semester SGPA.
The split is grouped by student to prevent the same student appearing in
both training and test sets.
"""
from pathlib import Path
import json
import joblib
import numpy as np
import pandas as pd

from sklearn.linear_model import LinearRegression
from sklearn.model_selection import GroupShuffleSplit
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from prepare_ml_dataset import prepare_dataset

FEATURES = [
    "previous_2_sgpa",
    "previous_1_sgpa",
    "previous_average_sgpa",
    "sgpa_change",
]


def train_and_evaluate(
    dataset_path="datasets/ml_sgpa_training_data.csv",
    model_path="models/sgpa_predictor.joblib",
    metrics_path="models/sgpa_model_metrics.json",
):
    data_file = Path(dataset_path)
    if not data_file.exists():
        print("Dataset missing. Preparing it from MySQL...")
        prepare_dataset(dataset_path)

    data = pd.read_csv(data_file)
    required = FEATURES + ["target_sgpa", "student_id"]
    missing = [column for column in required if column not in data.columns]
    if missing:
        raise ValueError(f"Missing dataset columns: {missing}")

    data = data.dropna(subset=required).copy()
    if len(data) < 10 or data["student_id"].nunique() < 2:
        raise ValueError(
            "Need at least 10 examples from at least 2 different students."
        )

    X = data[FEATURES].astype(float)
    y = data["target_sgpa"].astype(float)
    groups = data["student_id"]

    splitter = GroupShuffleSplit(
        n_splits=1, test_size=0.20, random_state=42
    )
    train_idx, test_idx = next(splitter.split(X, y, groups=groups))
    X_train, X_test = X.iloc[train_idx], X.iloc[test_idx]
    y_train, y_test = y.iloc[train_idx], y.iloc[test_idx]

    model = LinearRegression()
    model.fit(X_train, y_train)
    predictions = np.clip(model.predict(X_test), 0.0, 10.0)

    mae = float(mean_absolute_error(y_test, predictions))
    rmse = float(np.sqrt(mean_squared_error(y_test, predictions)))
    r2 = float(r2_score(y_test, predictions)) if len(y_test) >= 2 else None

    model_file = Path(model_path)
    metrics_file = Path(metrics_path)
    model_file.parent.mkdir(parents=True, exist_ok=True)
    metrics_file.parent.mkdir(parents=True, exist_ok=True)

    joblib.dump({
        "model": model,
        "features": FEATURES,
        "target": "target_sgpa",
        "description": (
            "Experimental next-semester SGPA estimate from the two "
            "immediately preceding consecutive semester SGPAs."
        ),
    }, model_file)

    metrics = {
        "model": "LinearRegression",
        "total_examples": int(len(data)),
        "unique_students": int(data["student_id"].nunique()),
        "training_examples": int(len(train_idx)),
        "testing_examples": int(len(test_idx)),
        "training_students": int(groups.iloc[train_idx].nunique()),
        "testing_students": int(groups.iloc[test_idx].nunique()),
        "mae": mae,
        "rmse": rmse,
        "r2": r2,
        "note": (
            "Student-level holdout evaluation. Predictions are estimates, "
            "not official results or guaranteed outcomes."
        ),
    }
    metrics_file.write_text(json.dumps(metrics, indent=4), encoding="utf-8")

    print("\nMODEL TRAINING COMPLETED")
    print("------------------------")
    print(f"Total examples: {len(data)}")
    print(f"Unique students: {data['student_id'].nunique()}")
    print(f"Training examples: {len(train_idx)}")
    print(f"Testing examples: {len(test_idx)}")
    print(f"MAE:  {mae:.4f} SGPA")
    print(f"RMSE: {rmse:.4f} SGPA")
    print(f"R²:   {r2:.4f}" if r2 is not None else "R²: not available")
    print(f"Saved model: {model_file.resolve()}")
    print(f"Saved metrics: {metrics_file.resolve()}")

    print("\nSample predictions:")
    sample = pd.DataFrame({
        "Actual SGPA": y_test.iloc[:10].to_numpy(),
        "Predicted SGPA": predictions[:10],
    })
    print(sample.round(3).to_string(index=False))
    return model, metrics


if __name__ == "__main__":
    train_and_evaluate()
