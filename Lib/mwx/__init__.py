#! python3
"""mwxlib framework (based on matplotlib/wx)
"""
from .framework import __version__, __author__  # noqa
from .framework import FSM, Menu, MenuBar, StatusBar, Frame, MiniFrame  # noqa

## Controls
from .controls import Param, LParam, ControlPanel, Clipboard, Icon  # noqa
from .controls import Button, ToggleButton, TextBox, Choice, Gauge, Indicator  # noqa

## Plugman
# from .graphman import Frame as GraphmanFrame, Layer, Thread, Graph
# from .matplot2 import MatplotPanel
# from .matplot2g import GraphPlot
# from .matplot2lg import LinePlot, LineProfile, Histogram

## Gnuplot
# from .mgplt import Gnuplot, GnuplotFrame

from .testsuite import deb
