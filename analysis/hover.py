"""Common hover presentation for shared dashboard charts."""


def compact_hover(figure):
    figure.update_layout(
        hovermode="closest",
        hoverlabel=dict(font=dict(family="Arial, sans-serif", size=10), namelength=24),
    )
    return figure
