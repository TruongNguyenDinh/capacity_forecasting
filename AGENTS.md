# Repository Guidelines

## Project Structure & Module Organization

This is a wind farm capacity forecasting project with a Python ML pipeline and a live dashboard. `preprocessing/` contains cleaning, dataset preparation, and per-model input builders; `datamining/` holds exploratory analyses; `models/` contains LSTM, XGBoost, and Temporal Fusion Transformer builders plus saved artifacts (`models/<model>_<horizon>/`). `training/` contains horizon-specific training scripts; `evaluation/` contains checkpoint evaluation and plotting scripts; `inference/` holds standalone forecast scripts. `webapp/` is the Python inference service (and an older Streamlit app), `web/` is the React + Node.js dashboard, and `ec2-deploy/` is the cloud receiver copy. `dataset/` stores raw, reference, and final datasets, while `docs/` holds reports. Keep new code in the matching package and avoid committing generated checkpoints, notebook outputs, or data copies unless required for the change.

## Build, Test, and Development Commands

Set up the environment with `python -m venv .venv`, activate it, then install the dependencies using `python -m pip install -r requirements.txt`. Run Python entry points from the repository root as modules: rebuild the dataset with `python -m preprocessing.prepare_new_dataset`, train with `python -m training.train_xgboost --horizon 10m`, `python -m training.train_lstm 1w`, or `python -m training.train_tft --horizon 1h`, and evaluate with `python -m evaluation.evaluate_lstm 15m` or `python -m evaluation.evaluate_tft 10m`. Training overwrites artifacts under `models/`; run it only when intended. For the dashboard, run `npm ci`, `npm run build`, and `PORT=8502 npm run start` from `web/` (Node >= 22.12, inside WSL). See `README.md` and `web/README.md` for details.

## Coding Style & Naming Conventions

Use Python with four-space indentation and follow nearby code. Name modules and functions in `snake_case`, classes in `CapWords`, and constants in `UPPER_SNAKE_CASE`. Keep preprocessing steps explicit and preserve time ordering when splitting forecasting data. No formatter or linter is configured, so keep imports tidy and changes consistent with existing modules.

## Testing Guidelines

Python tests live in `tests/` (`test_*.py`, `unittest`); run them with `.venv/bin/python -m unittest discover -s tests -p 'test_*.py'`. Node backend tests run with `npm test` from `web/`. Tests must not hit the network, train models, or write to the real SQLite databases. Cover data transformations, split boundaries, and model input/output shapes where relevant. Do not assume a coverage threshold; none is defined in the repository.

## Commit & Pull Request Guidelines

Recent commits use short imperative subjects, often with a `feat:` prefix (for example, `feat: tft model`). Keep subjects concise and focused. Pull requests should describe the forecasting or data change, note affected datasets/models, include validation steps and results, and attach plots or notebook output when it helps reviewers assess model behavior.

## Data & Configuration

`requirements.txt` is the dependency source of truth. Keep machine-specific settings and credentials out of committed files. Treat source and prepared datasets as potentially sensitive; document any data assumptions, units, and date ranges when changing their processing.
