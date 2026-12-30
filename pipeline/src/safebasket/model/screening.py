import numpy as np
from numpy.typing import NDArray

from safebasket.contracts.calibration import InspectionRecord
from safebasket.contracts.reference import City


def screening_scores(
    train: list[InspectionRecord], candidates: list[InspectionRecord], cities: dict[str, City]
) -> NDArray[np.float64]:
    import lightgbm as lgb

    if max(r.inspection_date for r in train) >= min(r.inspection_date for r in candidates):
        raise ValueError("Training must precede screening")
    n = np.array([r.sample_count for r in train], dtype=float)
    k = np.array([r.fail_count for r in train], dtype=float)
    if k.sum() in (0, n.sum()):
        return np.full(len(candidates), (k.sum() + 0.5) / (n.sum() + 1), dtype=np.float64)

    categories = np.array(
        [
            (
                cities[r.adcode].province,
                r.adcode,
                r.storage,
                f"{cities[r.adcode].province}:{r.storage}",
            )
            for r in train + candidates
        ]
    )
    features = np.column_stack(
        [col[:, None] == np.unique(col[: len(train)]) for col in categories.T]
    ).astype(np.float64)
    x = features[: len(train)]
    weights = np.concatenate([n - k, k])
    mask = weights > 0
    labels = np.repeat([0.0, 1.0], len(train))
    dataset = lgb.Dataset(np.vstack([x, x])[mask], label=labels[mask], weight=weights[mask])
    model = lgb.train(
        {
            "objective": "binary",
            "learning_rate": 0.05,
            "num_leaves": 7,
            "max_depth": 3,
            "min_data_in_leaf": 10,
            "min_sum_hessian_in_leaf": 2.0,
            "lambda_l2": 2.0,
            "seed": 42,
            "deterministic": True,
            "force_col_wise": True,
            "num_threads": 1,
            "verbosity": -1,
        },
        dataset,
        num_boost_round=80,
    )
    return np.asarray(model.predict(features[len(train) :], num_threads=1), dtype=np.float64)
