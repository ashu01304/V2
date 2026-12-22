"""One focused visual per intraday research method, using held-out outcomes."""

import numpy as np
import plotly.graph_objects as go

from .intraday_patterns import METHODS

GREEN, RED, GREY = '#299b4b', '#bc382e', '#8d9398'
BACKGROUND = '#222222'
PROBABILITY = [(0, '#a4342d'), (.4, '#963e36'), (.48, '#686868'), (.52, '#686868'),
               (.6, '#5b9271'), (.7, '#29874b'), (1, '#087735')]
DIRECTIONAL = [(0, '#96382e'), (.5, '#292929'), (1, '#2b7845')]


def _colour(value, palette, low, high):
    if value is None or not np.isfinite(value):
        return '#2a2a2a'
    position = float(np.clip((value - low) / max(high - low, 1e-12), 0, 1))
    for (a, ca), (b, cb) in zip(palette, palette[1:]):
        if position <= b:
            ratio = (position - a) / (b - a)
            rgb = [round(int(ca[i:i+2], 16) * (1-ratio) + int(cb[i:i+2], 16) * ratio) for i in (1, 3, 5)]
            return f'rgb({rgb[0]},{rgb[1]},{rgb[2]})'
    return palette[-1][1]


def _tiles(figure, z, x, y, details, palette, low, high, *, percentages=False):
    if not x or not y:
        return
    # Keep the heatmap as the interactive hit area; SVG paths supply rounded tiles.
    figure.add_trace(go.Heatmap(z=z, x=x, y=y, customdata=details, opacity=0,
        zmin=low, zmax=high, colorscale=palette, showscale=False, hoverongaps=False,
        hovertemplate='%{y} · %{x}<br>Value %{z:.1f}' + ('%' if percentages else '') +
                      '<br>Held-out samples %{customdata[0]}<extra></extra>'))
    for i, row in enumerate(z):
        for j, value in enumerate(row):
            left, right, top, bottom, r = j-.45, j+.45, i-.42, i+.42, .08
            path = (f'M {left+r},{top} L {right-r},{top} Q {right},{top} {right},{top+r} '
                    f'L {right},{bottom-r} Q {right},{bottom} {right-r},{bottom} '
                    f'L {left+r},{bottom} Q {left},{bottom} {left},{bottom-r} '
                    f'L {left},{top+r} Q {left},{top} {left+r},{top} Z')
            figure.add_shape(type='path', path=path, xref='x', yref='y', line={'width': 0},
                             fillcolor=_colour(value, palette, low, high), layer='below')
            if percentages and value is not None and np.isfinite(value):
                figure.add_annotation(x=j, y=i, xref='x', yref='y', text=f'{value:.0f}%', showarrow=False,
                                      font={'size': 15, 'color': '#f5f5f5'})
    figure.update_xaxes(showgrid=False, zeroline=False, tickangle=0, range=[-.5, max(.5, len(x)-.5)])
    figure.update_yaxes(showgrid=False, zeroline=False, autorange=False, range=[len(y)-.5, -.5],
                        tickmode='array', tickvals=list(range(len(y))), ticktext=y)
    if percentages:
        figure.update_xaxes(tickmode='array', tickvals=list(range(len(x))), ticktext=x)


def _legend(figure, name, colour):
    figure.add_trace(go.Scatter(x=[None], y=[None], mode='markers', marker={'color': colour, 'size': 8, 'symbol': 'square'},
                               name=name, hoverinfo='skip', showlegend=True))


def chart(title='', message=None):
    figure = go.Figure().update_layout(
        template='plotly_dark', paper_bgcolor=BACKGROUND, plot_bgcolor=BACKGROUND,
        title={'text': title, 'font': {'size': 15, 'color': '#e0e0e0'}, 'x': .5, 'xanchor': 'center'}, height=510,
        margin={'l': 70, 'r': 35, 't': 65, 'b': 90}, font={'color': '#d0d0d0', 'family': 'Segoe UI, Arial, sans-serif', 'size': 13},
        xaxis={'showgrid': False, 'zeroline': False, 'showline': False, 'ticks': '', 'automargin': True},
        yaxis={'gridcolor': '#343434', 'zerolinecolor': '#5d5d5d', 'showline': False, 'ticks': '', 'nticks': 5, 'automargin': True},
        legend={'orientation': 'h', 'x': .5, 'xanchor': 'center', 'y': -.2, 'yanchor': 'top', 'font': {'size': 11}, 'traceorder': 'normal'},
        hovermode='closest', hoverlabel={'bgcolor': '#303030', 'font': {'color': '#f5f5f5', 'size': 12}},
    )
    if message:
        figure.add_annotation(text=message, x=.5, y=.5, xref='paper', yref='paper', showarrow=False)
    return figure


def method_figure(report, method, horizon=3, side=1, metric='mean', window=5):
    if report is None:
        return chart(message='Select a contract and run analysis.')
    rows = [r for r in report.rows if r['method'] == method and r['horizon'] == horizon]
    figure = chart(METHODS[method])
    if method == 'autocorrelation':
        points = report.acf
        figure.add_trace(go.Scatter(x=[r['lag'] for r in points], y=[r['band'] for r in points],
            mode='lines', line={'width': 0}, showlegend=False, hoverinfo='skip'))
        figure.add_trace(go.Scatter(x=[r['lag'] for r in points],
            y=[-r['band'] if r['band'] is not None else None for r in points],
            fill='tonexty', fillcolor='rgba(148,163,184,.15)', mode='lines', line={'width': 0},
            name='Approx. confidence band', legendrank=3, hoverinfo='skip'))
        for positive, name, colour, rank in ((True, 'Continuation', GREEN, 1), (False, 'Reversal', RED, 2)):
            figure.add_trace(go.Bar(x=[r['lag'] for r in points],
                y=[r['test'] if r['test'] is not None and (r['test'] >= 0) == positive else None for r in points],
                width=.65, marker_color=colour, customdata=[[r['samples'], r['train']] for r in points],
                name=name, legendrank=rank,
                hovertemplate='Lag %{x} candles<br>Correlation %{y:.3f}<br>Pairs %{customdata[0]}<br>Discovery %{customdata[1]:.3f}<extra></extra>'))
        extent = [abs(r[key]) for r in points for key in ('test', 'band') if r[key] is not None]
        limit = min(1, max(.1, max(extent, default=.1) * 1.2))
        ticks = sorted(set(np.linspace(1, len(points), min(8, len(points))).round().astype(int))) if points else []
        figure.update_layout(barmode='overlay')
        figure.update_xaxes(title=f'Lag (candles · {report.timeframe}m each)', tickmode='array', tickvals=ticks)
        figure.update_yaxes(title=None, range=[-limit, limit], tickformat='.2f')
    elif method == 'time':
        slots = sorted({r['slot'] for r in rows})
        key = {(r['day'], r['slot']): r for r in rows}
        clocks = [f'{((17 * 60 + s) // 60) % 24:02d}:{s % 60:02d}' for s in slots]
        z, details = [], []
        for day in range(5):
            cells = [key.get((day, slot), {}) for slot in slots]
            z.append([r.get(metric) if r.get('samples', 0) else None for r in cells])
            details.append([[r.get('samples', 0), r.get('id', '')] for r in cells])
        probability = metric == 'up'
        finite = [abs(v) for row in z for v in row if v is not None and np.isfinite(v)]
        bound = max(finite, default=1) or 1
        palette = [(0, '#292929'), (1, '#7897ab')] if metric == 'std' else DIRECTIONAL
        _tiles(figure, z, clocks, ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'], details, palette,
               0 if probability or metric == 'std' else -bound, 100 if probability else bound)
        _legend(figure, 'Lower' if probability else 'Negative' if metric == 'mean' else 'Lower volatility', palette[0][1])
        _legend(figure, 'Higher' if probability else 'Positive' if metric == 'mean' else 'Higher volatility', palette[-1][1])
        figure.update_xaxes(title='Time of day · Chicago', nticks=12)
        figure.update_yaxes(title=None)
    elif method == 'conditional':
        rows = [r for r in rows if r['side'] == side]
        thresholds = sorted({r['threshold'] for r in rows})
        durations = sorted({r['duration'] for r in rows})
        lookup = {(r['threshold'], r['duration']): r for r in rows}
        z, details = [], []
        for threshold in thresholds:
            cells = [lookup.get((threshold, duration), {}) for duration in durations]
            z.append([r.get('down' if side == 1 else 'up') for r in cells])
            details.append([[r.get('samples', 0), r.get('id', '')] for r in cells])
        _tiles(figure, z, [f'{d} candles' for d in durations], [f'{t} ticks' for t in thresholds], details,
               PROBABILITY, 0, 100, percentages=True)
        figure.update_layout(title_text=f'Probability of reversal in next {horizon} candles ({horizon * report.timeframe}m)')
        figure.update_xaxes(title='Duration of initial movement')
        figure.update_yaxes(title=None)
    elif method == 'consecutive':
        rows = sorted((r for r in rows if r['side'] == side), key=lambda r: r['streak'])
        for key, name, color in [('down' if side == 1 else 'up', 'Reversal', GREEN),
                                 ('up' if side == 1 else 'down', 'Continuation', RED), ('flat', 'Unchanged', GREY)]:
            figure.add_trace(go.Bar(x=[r['streak'] for r in rows], y=[r[key] for r in rows], name=name,
                marker_color=color, width=.68, texttemplate='%{y:.0f}%' if name == 'Reversal' else '', textposition='inside',
                customdata=[[r['samples'], r['id']] for r in rows],
                hovertemplate='%{x} consecutive candle changes<br>%{y:.1f}%<br>Held-out samples %{customdata[0]}<extra></extra>'))
        figure.update_layout(barmode='stack')
        figure.add_hline(y=50, line_dash='dash', line_color=GREY)
        figure.update_xaxes(title='Number of consecutive candles', dtick=1)
        figure.update_yaxes(title=None, range=[0, 100], tickmode='array', tickvals=[0, 50, 100], ticktext=['0%', '50%', '100%'])
    elif method == 'matching':
        candidates = [r for r in rows if r['window'] == window]
        selected = next((r for r in candidates if r['active'] and r['samples']), None)
        if selected is None:
            historical = sorted((r for r in candidates if r['samples']), key=lambda r: (r['q'], -r['samples']))
            selected = historical[0] if historical else None
        if selected is None:
            figure.add_annotation(text='No held-out historical matches are available for this reference window.',
                                  x=.5, y=.5, xref='paper', yref='paper', showarrow=False)
        else:
            return outcome_figure(report, selected, matching=True)
    if method != 'autocorrelation' and not rows:
        figure.add_annotation(text='No patterns have at least 8 discovery observations at these settings.',
                              x=.5, y=.5, xref='paper', yref='paper', showarrow=False)
    figure.update_layout(uirevision=f'{report.timeframe}:{method}:{horizon}:{side}:{metric}:{window}')
    return figure


def outcome_figure(report, row, matching=False):
    figure = chart(row['pattern'] + f" · next {row['horizon']} candles ({row['horizon'] * report.timeframe}m)")
    offsets, paths = report.paths(row)
    if not len(paths):
        return chart(message='No complete, non-overlapping outcomes in held-out validation.')
    history, future = offsets <= 0, offsets >= 0
    # Separate, equally sized before/after panels match the reference design.
    # Section captions and hover show the true candle counts on each side.
    display_x = np.where(offsets <= 0, offsets / max(row['lookback'], 1), offsets / row['horizon'])
    if matching:
        for index, values in enumerate(paths[:25]):
            figure.add_trace(go.Scatter(x=display_x, y=values, mode='lines', line={'color': 'rgba(150,165,178,.28)', 'width': 1.2},
                                       showlegend=index == 0, name='Historical matches', legendrank=2, hoverinfo='skip'))
        training = report.events[row['id']]['train']
        last = len(report.frame) - 1 if row['active'] else training[len(training)//2]
        prices = report.frame.price.to_numpy()
        reference = prices[last + offsets[history]] - prices[last]
        figure.add_trace(go.Scatter(x=display_x[history], y=reference,
                                   name='Latest reference pattern' if row['active'] else 'Discovery reference pattern', legendrank=1,
                                   customdata=offsets[history], hovertemplate='%{customdata} candles<br>%{y:.2f} ticks<extra>Reference</extra>',
                                   line={'color': '#f5f5f5', 'width': 3.5}))
    else:
        figure.add_trace(go.Scatter(x=display_x[history], y=np.mean(paths[:, history], axis=0), name='Trigger pattern', legendrank=1,
                                   customdata=offsets[history], hovertemplate='%{customdata} candles<br>%{y:.2f} ticks<extra>Historical pattern</extra>',
                                   line={'color': '#8799ad', 'width': 3.5}))
    if not matching:
        lower, upper = np.quantile(paths[:, future], [.1, .9], axis=0)
        figure.add_trace(go.Scatter(x=display_x[future], y=upper, mode='lines', line={'width': 0}, showlegend=False, hoverinfo='skip'))
        figure.add_trace(go.Scatter(x=display_x[future], y=lower, mode='lines', line={'width': 0}, fill='tonexty',
                                   fillcolor='rgba(37,134,65,.18)', name='Outcome variability (10–90%)', legendrank=3, hoverinfo='skip'))
    figure.add_trace(go.Scatter(x=display_x[future], y=np.mean(paths[:, future], axis=0), name='Average held-out outcome',
                               legendrank=3 if matching else 2, customdata=offsets[future],
                               hovertemplate='%{customdata} candles ahead<br>%{y:.2f} ticks<extra>Average outcome</extra>',
                               line={'color': '#e05b50' if matching else '#2fb65a', 'width': 3.5, 'dash': 'dash'}))
    figure.add_vline(x=0, line_dash='dash', line_color=GREY)
    figure.add_annotation(x=0, y=1.04, xref='x', yref='paper', text='Signal', showarrow=False, font={'size': 15, 'color': '#e5e5e5'})
    for x, title, count in ((-.52, 'Matching patterns' if matching else 'Historical pattern', row['lookback']),
                            (.52, 'Subsequent movements' if matching else 'Average outcome', row['horizon'])):
        figure.add_annotation(x=x, y=-.08, xref='x', yref='paper', text=title, showarrow=False, font={'size': 14})
        figure.add_annotation(x=x, y=-.16, xref='x', yref='paper', text=f'{count} candles · {count * report.timeframe}m',
                              showarrow=False, font={'size': 10, 'color': '#999999'})
    figure.update_xaxes(title=None, range=[-1.04, 1.04], showticklabels=False)
    figure.update_yaxes(title=None, showticklabels=False, nticks=5, zeroline=False)
    figure.update_layout(uirevision=f'{report.timeframe}:{row["id"]}', margin={'l': 35, 'r': 35, 't': 80, 'b': 110},
                         title={'text': row['pattern'] + f" · next {row['horizon']} candles ({row['horizon'] * report.timeframe}m)"
                                + (' · historical example' if matching and not row['active'] else ''),
                                'font': {'size': 12}, 'x': .03, 'xanchor': 'left'},
                         legend={'y': -.26})
    return figure


def distribution_figure(report, row):
    values = report.frame.price.to_numpy()
    indices = report.events[row['id']]['test']
    outcomes = values[indices + row['horizon']] - values[indices]
    figure = chart('Held-out outcome distribution')
    figure.add_trace(go.Histogram(x=outcomes, nbinsx=25, marker_color='#60a5fa', name='Occurrences'))
    figure.add_vline(x=0, line_dash='dash', line_color=GREY)
    figure.update_xaxes(title='Subsequent movement (ticks)')
    figure.update_yaxes(title='Occurrences')
    figure.update_layout(height=300, showlegend=False)
    return figure
