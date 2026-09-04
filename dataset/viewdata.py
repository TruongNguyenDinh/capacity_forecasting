from pathlib import Path
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
FILE = BASE_DIR / "data.csv"

df = pd.read_csv(FILE)

print("=" * 60)
print("DATASET OVERVIEW")
print("=" * 60)

print("File:", FILE)
print("Shape:", df.shape)
print("Rows:", len(df))
print("Columns:", len(df.columns))

print("\nColumns:")
for i, col in enumerate(df.columns):
    print(f"{i:3}: {col}")

print("\n" + "=" * 60)
print("FIRST 20 ROWS")
print("=" * 60)

print(df.head(20).to_string())

print("\n" + "=" * 60)
print("DATA TYPES")
print("=" * 60)

print(df.dtypes)

print("\n" + "=" * 60)
print("MISSING VALUES")
print("=" * 60)

missing = pd.DataFrame({
    "missing_count": df.isnull().sum(),
    "missing_percent": df.isnull().mean() * 100
})

print(missing.sort_values("missing_count", ascending=False).to_string())

print("\n" + "=" * 60)
print("DUPLICATES")
print("=" * 60)

print("Duplicate rows:", df.duplicated().sum())

print("\n" + "=" * 60)
print("STATISTICS")
print("=" * 60)

print(df.describe(include="all").T.to_string())