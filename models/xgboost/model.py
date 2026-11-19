from xgboost import XGBRegressor


def create_model(**overrides):
    """Create a CPU-default XGBoost regressor for a prepared horizon table.

    Set ``early_stopping_rounds`` here and provide an ``eval_set`` at fit time
    when using early stopping. Fitting is intentionally kept outside this factory.
    """
    parameters = dict(
        n_estimators=2000,
        learning_rate=0.03,
        max_depth=8,
        min_child_weight=2,
        subsample=0.9,
        colsample_bytree=0.9,
        objective="reg:squarederror",
        tree_method="hist",
        device="cpu",
        eval_metric="mae",
        random_state=42,
    )
    parameters.update(overrides)
    return XGBRegressor(**parameters)
