"""Causal N-tick reversal simulation on observed minute prices, one position at a time."""

import math

import numpy as np
import pandas as pd

from .intraday_moves import threshold_signals


def backtest_threshold_moves(timestamps, prices, tick, minimum_ticks=5, pullback_ticks=1, cost_ticks=0, trade_side='both'):
    """Enter against the move at its N-tick crossing; TP/SL use half its size at entry.

    Entry/exit fills use the observed minute price, including overshoots. Positions
    remain open across gaps/days until an observed exit or the end of the sample.
    Unfinished positions are marked, never treated as completed trades.
    """
    if not math.isfinite(cost_ticks) or cost_ticks < 0:
        raise ValueError('Round-trip costs must be zero or greater')
    if trade_side not in ('both', 'long', 'short'):
        raise ValueError('Trade direction must be long, short, or both')
    times = pd.DatetimeIndex(timestamps)
    values = np.asarray(prices, dtype=float)
    if len(times) != len(values) or not np.isfinite(values).all():
        raise ValueError('Backtest needs matching timestamps and finite prices')
    if len(times) and (not times.is_monotonic_increasing or times.has_duplicates):
        raise ValueError('Backtest timestamps must increase without duplicates')
    moves = threshold_signals(times, values, tick, minimum_ticks, pullback_ticks)
    signals = {move['signal_index']: move for move in moves}
    trades, equity = [], []
    position, realized, ignored, filtered = None, 0., 0, 0

    def label(index):
        return times[index].tz_convert('Europe/London').strftime('%Y-%m-%d %H:%M')

    def marked_ticks(trade, price):
        return trade['sign'] * (price - trade['entry_price']) / tick

    for i, price in enumerate(values):
        if position is not None and i > position['entry_index']:
            gross = float(marked_ticks(position, price))
            risk = position['risk_ticks']
            reason = 'TP' if gross >= risk - 1e-8 else 'SL' if gross <= -risk + 1e-8 else None
            if reason:
                position.update(exit_index=i, exit_time=label(i), exit_price=float(price),
                                status=reason, gross_ticks=gross, net_ticks=gross - cost_ticks,
                                r_multiple=(gross - cost_ticks) / risk,
                                holding_minutes=float((times[i] - times[position['entry_index']]) / pd.Timedelta(minutes=1)))
                realized += position['net_ticks']
                trades.append(position)
                position = None
        move = signals.get(i)
        if move:
            sign = -1 if move['change_ticks'] > 0 else 1
            side = 'long' if sign > 0 else 'short'
            if trade_side != 'both' and side != trade_side:
                filtered += 1
            elif position is not None:
                ignored += 1
            else:
                risk = abs(move['change_ticks']) / 2
                position = dict(
                    trade_id=len(trades) + 1, sign=sign, direction='Long' if sign > 0 else 'Short',
                    entry_index=i, entry_time=label(i), entry_price=float(price),
                    move_start=label(move['start']), trigger_time=label(move['end']),
                    trigger_change_ticks=move['change_ticks'], risk_ticks=risk,
                    target_price=float(price + sign * risk * tick),
                    stop_price=float(price - sign * risk * tick), cost_ticks=float(cost_ticks),
                )
        floating = marked_ticks(position, price) - cost_ticks if position is not None else 0.
        equity.append(float(realized + floating))
    if position is not None:
        gross = float(marked_ticks(position, values[-1]))
        position.update(exit_index=None, exit_time=None, exit_price=None, status='OPEN',
                        mark_time=label(len(values) - 1), mark_price=float(values[-1]),
                        gross_ticks=gross, net_ticks=gross - cost_ticks,
                        r_multiple=(gross - cost_ticks) / position['risk_ticks'],
                        holding_minutes=float((times[-1] - times[position['entry_index']]) / pd.Timedelta(minutes=1)))
        trades.append(position)
    closed = [trade for trade in trades if trade['status'] != 'OPEN']
    pnls = [trade['net_ticks'] for trade in closed]
    gains = sum(pnl for pnl in pnls if pnl > 1e-8)
    losses = -sum(pnl for pnl in pnls if pnl < -1e-8)
    curve = np.r_[0., equity]
    drawdown = float(np.max(np.maximum.accumulate(curve) - curve))
    summary = dict(
        signals=len(signals), skipped_signals=ignored, filtered_signals=filtered, trade_side=trade_side,
        closed_trades=len(closed),
        open_trades=int(position is not None), wins=sum(pnl > 1e-8 for pnl in pnls),
        losses=sum(pnl < -1e-8 for pnl in pnls), breakeven=sum(abs(pnl) <= 1e-8 for pnl in pnls),
        win_rate=(sum(pnl > 1e-8 for pnl in pnls) / len(closed) * 100) if closed else None,
        net_ticks=float(sum(pnls)), gross_ticks=float(sum(trade['gross_ticks'] for trade in closed)),
        expectancy_ticks=float(np.mean(pnls)) if closed else None,
        average_r=float(np.mean([trade['r_multiple'] for trade in closed])) if closed else None,
        profit_factor=(float(gains / losses) if losses else '∞' if gains else None),
        max_drawdown_ticks=drawdown, marked_equity_ticks=float(equity[-1]) if equity else 0.,
        unrealized_ticks=float(position['net_ticks']) if position is not None else 0.,
        tp_exits=sum(trade['status'] == 'TP' for trade in closed),
        sl_exits=sum(trade['status'] == 'SL' for trade in closed),
        cost_ticks=float(cost_ticks),
    )
    return dict(summary=summary, trades=trades, equity_ticks=equity)
