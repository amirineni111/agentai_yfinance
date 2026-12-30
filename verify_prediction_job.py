"""
Checks for daily_prediction_job.py on synthetic data. No database needed.
Run:  python verify_prediction_job.py
"""
import numpy as np
import pandas as pd

import daily_prediction_job as J


def pooled(n_days=400, n_tickers=30, seed=0):
    rng, days, frames = np.random.RandomState(seed), pd.bdate_range('2024-01-01', periods=n_days), []
    for i in range(n_tickers):
        px = (10 + 50 * i) * np.exp(np.cumsum(rng.normal(0, .02, n_days)))
        frames.append(pd.DataFrame({'ticker': f'T{i}', 'trading_date': days, 'close_price': px}))
    return pd.concat(frames).sort_values('trading_date', kind='stable').reset_index(drop=True)


def test_target_stays_within_ticker():
    df = J.add_forward_returns(pooled())
    one = df[df.ticker == 'T3'].reset_index(drop=True)
    want = one.close_price.shift(-J.TARGET_BARS) / one.close_price - 1
    np.testing.assert_allclose(one.fwd_ret, want)
    assert df.groupby('ticker').fwd_ret.apply(lambda x: x.isna().sum()).eq(J.TARGET_BARS).all()


def test_folds_do_not_leak():
    d = pooled().trading_date
    uniq = np.sort(d.unique())
    folds = list(J.date_folds(d.values))
    assert len(folds) == J.WF_FOLDS
    for tr, te in folds:
        last_train = np.searchsorted(uniq, d.values[tr].max())
        first_test = np.searchsorted(uniq, d.values[te].min())
        assert last_train + J.TARGET_BARS < first_test, 'a training label reaches into the test period'


def test_grading_matches_sql_rule():
    fwd = np.array([.001, -.001, .001, .03, -.03])
    cls = np.array([2, 2, 1, 1, 0])
    assert J.graded_correct(cls, fwd, .02).tolist() == [1, 0, 1, 0, 1]


def test_training_rows_drop_unknown_and_split_rows():
    df = pd.DataFrame({'fwd_ret': [.01, np.nan, 30., -.9, .02], 'volatility_20': [.02, .02, .02, .02, 5.]})
    assert J.training_rows(df).index.tolist() == [0]


def test_rank_labels():
    r = pd.Series(np.random.RandomState(0).rand(1000)).rank(pct=True)
    lab = r.map(J.relative_label)
    assert (lab == 'OUTPERFORM').sum() == 100 and (lab == 'UNDERPERFORM').sum() == 100
    assert J.relative_label(None) is None


def test_gate():
    keep = dict(J.RANK_GATE_ENABLED)
    d = lambda *a, **k: J.decide_actionable(*a, **{**dict(price_suspect=False, stale=False, immaterial=False), **k})
    try:
        J.RANK_GATE_ENABLED['NSE 500'] = True
        assert d('NSE 500', 'UP', 10, 'OUTPERFORM') is None
        assert d('NSE 500', 'DOWN', 10, 'UNDERPERFORM') is None
        assert d('NSE 500', 'DOWN', 90, 'OUTPERFORM') == 'RANK_CONFLICT'
        assert d('NSE 500', 'UP', 90, 'NEUTRAL') == 'RANK_NEUTRAL'
        assert d('NSE 500', 'FLAT', 90, 'OUTPERFORM') == 'FLAT'
        assert d('NSE 500', 'UP', 90, 'OUTPERFORM', stale=True) == 'STALE_BAR'
        assert d('NSE 500', 'UP', 90, 'OUTPERFORM', price_suspect=True) == 'PRICE_ARTIFACT'
        J.RANK_GATE_ENABLED['NSE 500'] = False
        assert d('NSE 500', 'UP', J.ACTIONABLE_CONFIDENCE_MIN['NSE 500'] - 1, 'OUTPERFORM') == 'LOW_CONFIDENCE'
        assert d('Forex', 'UP', J.ACTIONABLE_CONFIDENCE_MIN['Forex'], None) is None
    finally:
        J.RANK_GATE_ENABLED.update(keep)


def test_index_features_are_not_constant():
    p = pooled(n_tickers=5)
    data = {t: g[['trading_date', 'close_price']].reset_index(drop=True) for t, g in p.groupby('ticker')}
    idx = J.load_index_returns(None, 'NSE 500', data)
    df = data['T1'].assign(volume=1e6, high_price=lambda x: x.close_price * 1.01, low_price=lambda x: x.close_price * .99)
    f = J.calculate_technical_indicators_v4(df, market_index_returns=idx)
    assert f.rel_strength.std() > 0 and f.index_return_20d.std() > 0


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn(); print('ok  ', name)
