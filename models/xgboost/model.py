from xgboost import XGBRegressor


def create_model():
    model = XGBRegressor(
        n_estimators=2000,
        learning_rate=0.03,
        max_depth=8,
        min_child_weight=2,
        subsample=0.9,
        colsample_bytree=0.9,
        objective="reg:squarederror",
        tree_method="hist",
        device="cuda",
        eval_metric="mae",
        early_stopping_rounds=100,
        random_state=42
    )

    return model