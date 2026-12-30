"""
READ-ONLY backtest for daily_prediction_job.py. Never writes to the database.

Uses the job's own loaders, features and training functions, so it measures
what ships. Folds are split and purged by date. Scores are evaluated on every
5th trading day, so the 5-bar outcomes do not overlap and t-stats are honest.

    python backtest_predictions.py build  --market "NSE 500"  --cache DIR
    python backtest_predictions.py run    --market "NSE 500"  --cache DIR --period recent
    python backtest_predictions.py report --market "NSE 500"  --cache DIR

Periods: `recent` = last 240 trading days, `early` = Jan 2024 up to `recent`.

Caveat: the universe is today's tickers, so delisted names are missing and
long-side returns are flattered. Compare models with each other, not with cash.
"""
import argparse
import os
import time

import numpy as np
import pandas as pd

import daily_prediction_job as J

COST = 0.002                                   # round trip
MIN_TURNOVER = {'NSE 500': 5e7, 'NASDAQ 100': 5e6, 'Forex': 0}
BASE_FEATURES = [f for f in J.SELECTED_FEATURES_V4 if f not in ('rel_strength', 'index_return_20d')] + J.SENTIMENT_FEATURES


def path(a, kind):
    return os.path.join(a.cache, f"{a.market.replace(' ', '_')}_{kind}.parquet")


def build(a):
    conn = J.get_db_connection()
    J.refresh_sector_map_from_db(conn, a.market)
    tickers = J.get_top_stocks(conn, a.market, None)['ticker'].tolist()
    data = J.bulk_load_stock_data(conn, a.market, tickers)
    idx = J.load_index_returns(conn, a.market, data)
    rsi = J.bulk_load_rsi_data(conn, a.market, tickers)
    sent = J.load_sentiment_data(conn, a.market)
    frames = []
    for sector, names in J.build_sector_groups(list(data), a.market).items():
        df, _ = J.pool_sector_data(names, data, rsi, idx, sector_sentiment_df=sent.get(sector))
        for n in names:
            data.pop(n, None); rsi.pop(n, None)
        if len(df) < J.MIN_SECTOR_SAMPLES:
            continue
        df['sector'] = sector
        g = df.groupby('ticker')['close_price']
        df['fwd7'] = (g.shift(-7) / df['close_price'] - 1).astype('float32')
        # Enter one bar later: signals are produced after the close, so the
        # signal-day close is not a price anyone can trade.
        df['fwd_delay'] = (g.shift(-(J.TARGET_BARS + 1)) / g.shift(-1) - 1).astype('float32')
        frames.append(df)
        print(f"  built {sector}: {len(df):,}", flush=True)
    out = pd.concat(frames, ignore_index=True)
    out['ticker'] = out['ticker'].astype('category'); out['sector'] = out['sector'].astype('category')
    out.to_parquet(path(a, 'panel'))
    print('panel', out.shape, out['trading_date'].min().date(), out['trading_date'].max().date())


def fit_baseline(tr):
    """The pre-v5 shipped model: 7-bar target, ~400 calendar days, newest 20% unused."""
    d = tr[tr['fwd7'].notna()]
    band = 0.5 * d.groupby('ticker', observed=True)['fwd7'].apply(lambda x: x.abs().median()).median()
    d = d.iloc[:int(len(d) * 0.8)]
    y = np.where(d['fwd7'] > band, 2, np.where(d['fwd7'] < -band, 0, 1))
    w = np.exp(1.2 * (np.arange(len(d)) / len(d) - 1))
    return J._fit_direction_pair(d[BASE_FEATURES].values, y, w / w.mean())


def run(a):
    t0 = time.time()
    need = dict.fromkeys(BASE_FEATURES + J.SELECTED_FEATURES_V4 + J.RANK_FEATURES + [
        'ticker', 'sector', 'trading_date', 'close_price', 'turnover_20', 'fwd_ret', 'fwd7', 'fwd_delay'])
    df = pd.read_parquet(path(a, 'panel'), columns=list(need))
    df = df.sort_values('trading_date', kind='stable', ignore_index=True)
    days = np.sort(df['trading_date'].unique())
    last = len(days) - J.TARGET_BARS - 2
    lo = last - (240 if a.market != 'Forex' else 200)
    if a.period == 'early':
        start, end, step = int(np.searchsorted(days, np.datetime64('2024-01-02'))), lo, 100
    else:
        start, end, step = lo, last, 60
    folds = [(q, min(q + step, end)) for q in range(start, end, step)]
    dates = df['trading_date'].values
    out = []
    for q0, q1 in folds:
        te_days = days[q0:q1:5]
        te = df[np.isin(dates, te_days) & df['fwd_ret'].notna().values & df['fwd_delay'].notna().values].copy()
        purge = J.TARGET_BARS + 1
        tr = df.iloc[:np.searchsorted(dates, days[q0 - purge])]      # sorted by date, so a view, not a copy
        band = 0.5 * (tr[tr['trading_date'] >= days[max(q0 - 275, 0)]].groupby('ticker', observed=True)['fwd_ret']
                      .apply(lambda x: x.abs().median()).median())
        band = float(np.clip(band, 0.008, 0.04)); te['band'] = band
        J.FLAT_THRESHOLD_7D_BY_MARKET[a.market] = band
        if a.market in J.RANK_MARKETS:
            te['rank_raw'] = J.rank_raw_score(J.train_rank_model(tr), te[J.RANK_FEATURES].values)
        for c in ('base', 'v5'):
            te[f'{c}_cls'] = -1; te[f'{c}_s'] = np.nan
        te['conf'] = np.nan
        base_tr = df.iloc[np.searchsorted(dates, days[max(q0 - 283, 0)]):np.searchsorted(dates, days[q0 - 8])]
        for sec, part in te.groupby('sector', observed=True):
            b = base_tr[base_tr['sector'] == sec]
            if len(b) >= J.MIN_SECTOR_SAMPLES:
                sc, m1, m2 = fit_baseline(b); X = J._scale(sc, part[BASE_FEATURES].values)
                p = (m1.predict_proba(X) + m2.predict_proba(X)) / 2
                te.loc[part.index, 'base_cls'] = p.argmax(1); te.loc[part.index, 'base_s'] = p[:, 2] - p[:, 0]
            s = tr[tr['sector'] == sec]
            if a.calibrate:              # full path, including the calibrator (about 4x slower)
                m1, m2, sc, wf, w1, w2, cal = J.train_sector_model(s, 7, a.market)
                if m1 is None:
                    continue
            else:                        # final fit only; no calibration needed
                s = J.training_rows(s); f = s['fwd_ret'].values
                sc, m1, m2 = J._fit_direction_pair(s[J.SELECTED_FEATURES_V4].values,
                    np.where(f > band, 2, np.where(f < -band, 0, 1)), J.recency_weights(s['trading_date'].values))
                w1 = w2 = .5; cal = None
            X = J._scale(sc, part[J.SELECTED_FEATURES_V4].values)
            p = w1 * m1.predict_proba(X) + w2 * m2.predict_proba(X); k = p.argmax(1)
            te.loc[part.index, 'v5_cls'] = k; te.loc[part.index, 'v5_s'] = p[:, 2] - p[:, 0]
            if cal is not None:
                te.loc[part.index, 'conf'] = [100 * cal.predict_for_class(x, c) for x, c in zip(p.max(1), k)]
        out.append(te[['ticker', 'sector', 'trading_date', 'close_price', 'turnover_20', 'fwd_ret', 'fwd_delay', 'band',
                       'base_cls', 'base_s', 'v5_cls', 'v5_s', 'conf'] + (['rank_raw'] if 'rank_raw' in te else [])])
        print(f"fold {pd.Timestamp(days[q0]).date()} rows {len(te):,} {time.time()-t0:.0f}s", flush=True)
    pd.concat(out).to_parquet(path(a, a.period))


def tstat(x):
    x = pd.Series(x).dropna()
    return x.mean() / x.std() * np.sqrt(len(x)) if len(x) > 2 and x.std() > 0 else np.nan


def ranking_line(d, score, ret):
    """Rank correlation, top/bottom-decile accuracy and spread, by day."""
    d = d[d[score].notna()].copy()
    d['r'] = d[ret].clip(-.5, .5)
    g = d.groupby('trading_date')
    d['x'] = d['r'] - g['r'].transform('median')
    d['a'], d['b'], d['pct'] = g[score].rank(), g['r'].rank(), g[score].rank(pct=True)
    ic = d.groupby('trading_date')[['a', 'b']].apply(lambda y: y['a'].corr(y['b']))
    top, bot = d[d.pct > 1 - J.RANK_TAIL], d[d.pct <= J.RANK_TAIL]
    acc = ((top.x > 0).sum() + (bot.x < 0).sum()) / max(len(top) + len(bot), 1)
    ls = (top.groupby('trading_date').x.mean() - bot.groupby('trading_date').x.mean())
    return (f"IC={ic.mean():+.4f} (t={tstat(ic):+.1f}, {len(ic)}d) tails={acc*100:.1f}% "
            f"[top {(top.x>0).mean()*100:.1f} / bot {(bot.x<0).mean()*100:.1f}] "
            f"L-S={ls.mean()*100:+.2f}% net={(ls.mean()-2*COST)*100:+.2f}% (t={tstat(ls-2*COST):+.1f})")


def direction_line(d, cls, mask=None):
    """Graded UP/DOWN accuracy minus the same-day base rate."""
    d = d.copy(); g = d.groupby('trading_date')['fwd_ret']
    d['up'], d['dn'] = g.transform(lambda x: (x > 0).mean()), g.transform(lambda x: (x < 0).mean())
    d = d[d[cls].isin([0, 2])] if mask is None else d[mask & d[cls].isin([0, 2])]
    if d.empty:
        return 'no rows'
    ok = np.where(d[cls] == 2, d.fwd_ret > 0, d.fwd_ret < 0).astype(float)
    e = pd.Series(ok - np.where(d[cls] == 2, d.up, d.dn), index=d.trading_date.values)
    return f"n={len(d):>6} acc={ok.mean()*100:.1f}% edge vs same-day base={e.mean()*100:+.2f}pp (t={tstat(e.groupby(level=0).mean()):+.1f})"


def report(a):
    for period in ('early', 'recent'):
        if not os.path.exists(path(a, period)):
            continue
        d = pd.read_parquet(path(a, period))
        liq = d[(d.turnover_20 >= MIN_TURNOVER[a.market])]
        print(f"\n=== {a.market} / {period}: {d.trading_date.min().date()} to {d.trading_date.max().date()}, "
              f"{len(d):,} rows, liquid {len(liq):,}")
        print('  up/down  current', direction_line(d, 'base_cls')); print('  up/down  v5     ', direction_line(d, 'v5_cls'))
        for name, sc in (('current', 'base_s'), ('v5 dir ', 'v5_s'), ('v5 rank', 'rank_raw')):
            if sc in d:
                print(f'  rank {name} all          ', ranking_line(d, sc, 'fwd_ret'))
                print(f'  rank {name} liquid+delay ', ranking_line(liq, sc, 'fwd_delay'))
        if 'rank_raw' in d:
            pct = d.groupby('trading_date')['rank_raw'].rank(pct=True)
            gate = ((pct > 1 - J.RANK_TAIL) & (d.v5_cls == 2)) | ((pct <= J.RANK_TAIL) & (d.v5_cls == 0))
            print(f'  rank gate + agreement ({gate.sum()/d.trading_date.nunique():.0f}/day):', direction_line(d, 'v5_cls', gate))
        if d.conf.notna().any():
            for t in (50, 55, 60):
                print(f'  confidence >= {t}:', direction_line(d, 'v5_cls', d.conf >= t))
            m = d.v5_cls.isin([0, 2]) & d.conf.notna(); z = d[m]
            ok = np.where(z.v5_cls == 2, z.fwd_ret > 0, z.fwd_ret < 0)
            print('  calibration:', '  '.join(f"{k.left:.0f}-{k.right:.0f}: said {v.c.mean():.0f} got {v.ok.mean()*100:.0f} (n={len(v)})"
                  for k, v in pd.DataFrame({'c': z.conf, 'ok': ok}).groupby(pd.cut(z.conf, [0, 45, 50, 55, 60, 100]), observed=True)))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['build', 'run', 'report'])
    ap.add_argument('--market', required=True, choices=list(J.MARKETS))
    ap.add_argument('--cache', required=True, help='Folder for intermediate parquet files')
    ap.add_argument('--period', choices=['early', 'recent'], default='recent')
    ap.add_argument('--threads', type=int, default=2)
    ap.add_argument('--calibrate', action='store_true', help='Also fit and test confidence (slow)')
    a = ap.parse_args()
    J.LGB_THREADS = a.threads
    os.makedirs(a.cache, exist_ok=True)
    {'build': build, 'run': run, 'report': report}[a.cmd](a)
