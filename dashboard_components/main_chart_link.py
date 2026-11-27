"""Open an exact linked structure without changing the main dashboard's matrix."""
import pandas as pd
import plotly.graph_objects as go

from analysis.expression import parse_expression
from analysis.plotting import SeasonalityPlotter
from analysis.seasonality import Seasonality
from market_data import MarketData
from .dashboard_links import read_chart_link


def message_figure(message, title='Linked structure'):
    figure = go.Figure()
    figure.add_annotation(text=message, x=.5, y=.5, xref='paper', yref='paper', showarrow=False)
    figure.update_layout(title=title, template='plotly_dark', paper_bgcolor='black',
                         plot_bgcolor='black', height=610)
    return figure


def load_linked_chart(search, saved_years=None):
    linked = read_chart_link(search)
    if linked is None:
        return None
    product, expression = linked['product'], linked['expression']
    anchor = parse_expression(expression)[0][1]
    year = 2000 + int(anchor[1:])
    years = max(2, min(100, int((saved_years or {}).get(product) or 4)))
    database = MarketData()
    seasonality = None
    try:
        seasonality = Seasonality(database)
        result = seasonality.working_day_expression_seasonality(
            product, expression, max(2000, year - years + 1), year, 400)
    finally:
        if seasonality is not None:
            seasonality.close()
        database.close()
    title = f'{product} {expression}'
    if not result.get('series'):
        return message_figure('No historical settlement data available for this structure.', title), None
    figure = SeasonalityPlotter().build_seasonality_figure(result, title, height=610)
    combined = result.get('combined', pd.DataFrame())
    window = max(400, int(abs(combined.index.min()))) if not combined.empty else 400
    selection = dict(symbol=product, expression=expression, contract=anchor,
                     strategy=expression, years=sorted(result['series']), window_days=window)
    return figure, selection
