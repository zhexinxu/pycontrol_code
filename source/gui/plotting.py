import time
import logging
from datetime import timedelta
import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtGui, QtWidgets, QtCore
from source.gui.settings import get_setting
from source.communication.pycboard import MsgType

# ----------------------------------------------------------------------------------------
# Task_plot
# ----------------------------------------------------------------------------------------


class Task_plot(QtWidgets.QWidget):
    """Widget for plotting the states, events and analog inputs output by a state machine."""

    def __init__(self, parent=None):
        super(QtWidgets.QWidget, self).__init__(parent)

        # Create widgets
        self.states_plot = States_plot(self, data_len=get_setting("plotting", "state_history_len"))
        self.events_plot = Events_plot(self, data_len=get_setting("plotting", "event_history_len"))
        self.analog_plot = Analog_plot(self, data_dur=get_setting("plotting", "analog_history_dur"))
        self.hygrostat_plot = Hygrostat_plot(self)
        self.run_clock = Run_clock(self.states_plot.axis)

        # Setup plots
        self.pause_button = QtWidgets.QPushButton()
        self.pause_button.setEnabled(False)
        self.pause_button.setCheckable(True)
        self.events_plot.axis.setXLink(self.states_plot.axis)
        self.analog_plot.axis.setXLink(self.states_plot.axis)
        self.analog_plot.axis.setVisible(False)

        # create layout

        self.layout = QtWidgets.QGridLayout()
        self.layout.addWidget(self.states_plot.axis, 0, 0, 1, 3)
        self.layout.addWidget(self.events_plot.axis, 1, 0, 1, 3)
        self.layout.addWidget(self.analog_plot.axis, 2, 0, 1, 3)
        self.layout.addWidget(self.hygrostat_plot.widget, 3, 0, 1, 3)
        self.layout.addWidget(self.pause_button, 4, 0, 1, 3, QtCore.Qt.AlignmentFlag.AlignCenter)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(self.layout)

        self.pause_button.clicked.connect(self.update_pause_btn_text)
        self.update_pause_btn_text()

    def set_state_machine(self, sm_info):
        # Initialise plots with state machine information.

        font = QtGui.QFont()  # inherits application font size
        metrics = QtGui.QFontMetrics(font)
        max_tick_label_width = max([metrics.horizontalAdvance(n) for n in list(sm_info.states) + list(sm_info.events)])
        padding = 10
        self.axiswidth = max_tick_label_width + padding

        self.states_plot.set_state_machine(sm_info)
        self.events_plot.set_state_machine(sm_info)
        self.analog_plot.set_state_machine(sm_info)

        # size the states and events plots relative to the number of states and events
        num_states = max(1, len(sm_info.states))
        num_events = max(1, len(sm_info.events))
        total = num_states + num_events
        states_fraction = num_states / total
        events_fraction = num_events / total

        if self.analog_plot.inputs:
            # state and event plots are 2/3 of the total height
            # analog plot is 1/3 of the total height
            self.analog_plot.axis.setVisible(True)
            self.events_plot.axis.getAxis("bottom").setLabel("")
            self.layout.setRowStretch(0, int(states_fraction * 66))  # States plot
            self.layout.setRowStretch(1, int(events_fraction * 66))  # Events plot
            self.layout.setRowStretch(2, 33)  # Analog plot
        else:
            # state and event plots
            self.analog_plot.axis.setVisible(False)
            self.events_plot.axis.getAxis("bottom").setLabel("Time (seconds)")
            self.layout.setRowStretch(0, int(states_fraction * 100))  # States plot
            self.layout.setRowStretch(1, int(events_fraction * 100))  # Events plot
            self.layout.setRowStretch(2, 0)  # No analog plot
        self.hide_hygrostat()

    def hygrostat_start(self, session):
        """Plot the readings of a run's hygrostat unit (a hygrostat_logger.Session) under the other plots."""
        if not session.plot_names:
            return self.hide_hygrostat()
        try:
            self.hygrostat_plot.run_start(session)
        except Exception:
            logging.exception("Hygrostat plot")
            return self.hide_hygrostat()
        self.events_plot.axis.getAxis("bottom").setLabel("")
        self.analog_plot.axis.getAxis("bottom").setLabel("")
        self.layout.setRowStretch(3, 25 * (len(session.plot_names) + len(session.scope)))  # Scopes: twice the height.

    def hide_hygrostat(self):
        self.hygrostat_plot.hide()
        self.layout.setRowStretch(3, 0)
        bottom_plot = self.analog_plot if self.analog_plot.inputs else self.events_plot
        bottom_plot.axis.getAxis("bottom").setLabel("Time (seconds)")

    def run_start(self, recording):
        self.pause_button.setChecked(False)
        self.pause_button.setEnabled(True)
        self.update_pause_btn_text()
        self.start_time = time.time()
        self.states_plot.run_start()
        self.events_plot.run_start()
        self.analog_plot.run_start()
        if recording:
            self.run_clock.recording()

    def run_stop(self):
        self.pause_button.setEnabled(False)
        self.run_clock.run_stop()
        self.hygrostat_plot.run_stop()

    def process_data(self, new_data):
        """Store new data from board."""
        self.states_plot.process_data(new_data)
        self.events_plot.process_data(new_data)
        self.analog_plot.process_data(new_data)

    def update(self):
        """Update plots."""
        if not self.pause_button.isChecked():
            run_time = time.time() - self.start_time
            self.states_plot.update(run_time)
            self.events_plot.update(run_time)
            self.analog_plot.update(run_time)
            self.hygrostat_plot.update()
            self.run_clock.update(run_time)

    def update_pause_btn_text(self):
        if self.pause_button.isChecked():
            self.pause_button.setText("Resume plotting")
            self.pause_button.setIcon(QtGui.QIcon("source/gui/icons/play.svg"))
        else:
            self.pause_button.setText("Pause plotting")
            self.pause_button.setIcon(QtGui.QIcon("source/gui/icons/pause.svg"))


# States_plot --------------------------------------------------------


class States_plot:
    def __init__(self, parent=None, data_len=100):
        self.task_plot = parent
        self.data_len = data_len
        self.axis = pg.PlotWidget(title="States")
        self.axis.showAxis("right")
        self.axis.hideAxis("left")
        self.axis.setRange(xRange=[-500.2, 0], padding=0)
        self.axis.setMouseEnabled(x=True, y=False)
        self.axis.showGrid(x=True, alpha=0.75)
        self.axis.setLimits(xMax=0)

    def set_state_machine(self, sm_info):
        self.state_IDs = list(sm_info.states.values())
        self.axis.clear()
        self.axis.getAxis("right").setTicks([[(i, n) for (n, i) in sm_info.states.items()]])
        self.axis.setYRange(min(self.state_IDs), max(self.state_IDs), padding=0.1)
        self.n_colours = len(sm_info.states) + len(sm_info.events)
        self.plots = {
            ID: self.axis.plot(pen=pg.mkPen(pg.intColor(ID, self.n_colours), width=3)) for ID in self.state_IDs
        }
        self.axis.getAxis("right").setWidth(self.task_plot.axiswidth)
        self.axis.getAxis("right").setStyle(hideOverlappingLabels=False)

    def run_start(self):
        self.data = np.zeros([self.data_len * 2, 2], int)
        for plot in self.plots.values():
            plot.setData(x=[], y=[])

    def process_data(self, new_data):
        """Store new data from board"""
        new_states = [nd for nd in new_data if nd.type == MsgType.STATE]
        if new_states:
            n_new = len(new_states)
            self.data = np.roll(self.data, -2 * n_new, axis=0)
            for i, nd in enumerate(new_states):  # Update data array.
                j = 2 * (-n_new + i)  # Index of state entry in self.data
                self.data[j - 1 :, 0] = nd.time
                self.data[j:, 1] = nd.content

    def update(self, run_time):
        """Update plots."""
        self.data[-1, 0] = run_time * 1000  # Update exit time of current state to current time.
        for ID in self.state_IDs:
            state_data = self.data[self.data[:, 1] == ID, :]
            timestamps, IDs = (state_data[:, 0] / 1000 - run_time, state_data[:, 1])
            if timestamps.size > 0:
                self.plots[ID].setData(x=timestamps, y=IDs, connect="pairs")


# Events_plot--------------------------------------------------------


class Events_plot:
    def __init__(self, parent=None, data_len=100):
        self.task_plot = parent
        self.axis = pg.PlotWidget(title="Events")
        self.axis.showAxis("right")
        self.axis.hideAxis("left")
        self.axis.setRange(xRange=[-500.2, 0], padding=0)
        self.axis.setMouseEnabled(x=True, y=False)
        self.axis.showGrid(x=True, alpha=0.75)
        self.axis.setLimits(xMax=0)
        self.event_IDs = []
        self.data_len = data_len

    def set_state_machine(self, sm_info):
        self.event_IDs = list(sm_info.events.values())
        self.axis.clear()
        self.axis.getAxis("right").setTicks([[(i, n) for (n, i) in sm_info.events.items()]])
        self.axis.getAxis("right").setStyle(hideOverlappingLabels=False)
        self.axis.getAxis("right").setWidth(self.task_plot.axiswidth)
        if self.event_IDs:  # Task has events.
            self.axis.setYRange(min(self.event_IDs), max(self.event_IDs), padding=0.1)
            self.n_colours = len(sm_info.states) + len(sm_info.events)
            self.plot = self.axis.plot(pen=None, symbol="o", symbolSize=6, symbolPen=None)

    def run_start(self):
        if not self.event_IDs:
            return  # State machine can have no events.
        self.plot.clear()
        self.data = np.zeros([self.data_len, 2])

    def process_data(self, new_data):
        """Store new data from board."""
        if not self.event_IDs:
            return  # State machine can have no events.
        new_events = [nd for nd in new_data if nd.type == MsgType.EVENT]
        if new_events:
            n_new = len(new_events)
            self.data = np.roll(self.data, -n_new, axis=0)
            for i, nd in enumerate(new_events):
                self.data[-n_new + i, 0] = nd.time / 1000
                self.data[-n_new + i, 1] = nd.content

    def update(self, run_time):
        """Update plots"""
        if not self.event_IDs:
            return
        self.plot.setData(
            x=self.data[:, 0] - run_time,
            y=self.data[:, 1],
            symbolBrush=[pg.intColor(ID) for ID in self.data[:, 1]],
        )


# ------------------------------------------------------------------------------------------


class Analog_plot:
    def __init__(self, parent=None, data_dur=10):
        self.task_plot = parent
        self.data_dur = data_dur
        self.axis = pg.PlotWidget(title="Analog")
        self.axis.showAxis("right")
        self.axis.hideAxis("left")
        self.axis.setRange(xRange=[-200.2, 0], padding=0)
        self.axis.setMouseEnabled(x=True, y=False)
        self.axis.showGrid(x=True, alpha=0.75)
        self.axis.setLimits(xMax=0)
        self.inputs = {}

    def set_state_machine(self, sm_info):
        self.inputs = {ID: ai for ID, ai in sm_info.analog_inputs.items() if ai["plot"]}
        if not self.inputs:
            return  # State machine may not have analog inputs.
        self.axis.clear()
        self.legend = self.axis.addLegend(offset=(10, 10))
        self.plots = {
            ID: self.axis.plot(name=ai["name"], pen=pg.mkPen(pg.intColor(i, len(self.inputs))))
            for i, (ID, ai) in enumerate(sorted(self.inputs.items()))
        }
        self.axis.getAxis("bottom").setLabel("Time (seconds)")
        self.axis.getAxis("right").setWidth(self.task_plot.axiswidth)

    def run_start(self):
        if not self.inputs:
            return  # State machine may not have analog inputs.
        for plot in self.plots.values():
            plot.clear()
        self.data = {ID: np.zeros([ai["fs"] * self.data_dur, 2]) for ID, ai in self.inputs.items()}
        self.updated_inputs = []

    def process_data(self, new_data):
        """Store new data from board."""
        if not self.inputs:
            return  # State machine may not have analog inputs.
        new_analog = [nd for nd in new_data if nd.type == MsgType.ANLOG]
        for na in new_analog:
            ID, data = na.content
            if ID in self.plots.keys():
                new_len = len(data)
                t = na.time / 1000 + np.arange(new_len) / self.inputs[ID]["fs"]
                self.data[ID] = np.roll(self.data[ID], -new_len, axis=0)
                self.data[ID][-new_len:, :] = np.vstack([t, data]).T

    def update(self, run_time):
        """Update plots."""
        if not self.inputs:
            return  # State machine may not have analog inputs.
        for ID in self.inputs.keys():
            self.plots[ID].setData(x=self.data[ID][:, 0] - run_time, y=self.data[ID][:, 1])


# Hygrostat_plot --------------------------------------------------------


class Hygrostat_plot:
    """Readings of a run's hygrostat unit from the Teensy's serial output, one plot per column,
    each labelled with its latest value (see source/communication/hygrostat_logger.py). Scope
    columns (therm) show every line of their last seconds on fixed axes of their own, like the
    recording notebook; the others show binned readings on the task plots' time axis."""

    def __init__(self, parent=None):
        self.task_plot = parent
        self.widget = QtWidgets.QWidget()
        self.layout = QtWidgets.QVBoxLayout(self.widget)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.widget.setVisible(False)
        self.session = None
        self.names = []  # Plotted columns.
        self.scope = {}  # Plotted columns drawn as scopes: y range.
        self.axes, self.curves, self.labels = [], [], []
        self.last_draw = 0

    def run_start(self, session):
        if session.plot_names != self.names or session.scope != self.scope:
            self.make_plots(session.plot_names, session.scope, session.scope_seconds)
        for curve in self.curves:
            curve.setData(x=[], y=[])
        self.session = session
        self.widget.setVisible(True)
        self.update(force=True)

    def make_plots(self, names, scope, scope_seconds):
        for axis in self.axes:
            self.layout.removeWidget(axis)
            axis.setParent(None)
            axis.deleteLater()
        self.names, self.scope = list(names), dict(scope)
        self.axes, self.curves, self.labels = [], [], []
        binned = [name for name in self.names if name not in self.scope]  # Same colours with or without the scope.
        for name in self.names:
            axis = pg.PlotWidget()
            axis.showAxis("right")
            axis.hideAxis("left")
            axis.showGrid(x=True, alpha=0.75)
            if name in self.scope:  # Fixed axes, as in the notebook's oscilloscope.
                axis.setMouseEnabled(x=False, y=False)
                axis.setMenuEnabled(False)
                axis.hideButtons()
                axis.setXRange(-scope_seconds, 0, padding=0)
                axis.setYRange(*self.scope[name], padding=0.03)  # Readings at the ends stay visible.
            else:
                axis.setMouseEnabled(x=True, y=False)
                axis.setLimits(xMax=0)
                axis.setXLink(self.task_plot.states_plot.axis)
            axis.setClipToView(True)
            axis.setDownsampling(auto=True, mode="peak")
            if hasattr(self.task_plot, "axiswidth"):
                axis.getAxis("right").setWidth(self.task_plot.axiswidth)
            label = pg.TextItem(text=name)
            axis.getViewBox().addItem(label, ignoreBounds=True)
            label.setParentItem(axis.getViewBox())
            label.setPos(10, -5)
            if name in self.scope:  # The thermistor trace: white, a little thicker than the others.
                pen = pg.mkPen("w", width=1.5)
            else:
                pen = pg.mkPen(pg.intColor(binned.index(name), len(binned)))
            self.curves.append(axis.plot(pen=pen))
            self.labels.append(label)
            self.axes.append(axis)
            self.layout.addWidget(axis, 2 if name in self.scope else 1)
        self.axes[-1].getAxis("bottom").setLabel("Time (seconds)")

    def update(self, force=False):
        """Redraw at most every 50 ms."""
        if self.session is None or (not force and time.time() - self.last_draw < 0.05):
            return
        self.last_draw = time.time()
        try:
            t, values = self.session.plot_data()
            texts = list(self.names)  # Labels: name and latest value.
            for i, name in enumerate(self.names):
                if name not in self.scope:
                    self.curves[i].setData(x=t, y=values[:, i])
                    if len(t):
                        texts[i] = f"{name}  {values[-1, i]:.1f}"
            if self.scope:
                t_lines, lines = self.session.scope_data()
                for j, name in enumerate(self.scope):
                    i = self.names.index(name)
                    self.curves[i].setData(x=t_lines, y=lines[:, j])
                    if len(t_lines):
                        texts[i] = f"{name}  {lines[-1, j]:.0f}"
                        if self.session.dac_name:
                            texts[i] += f"    {self.session.dac_name}  {lines[-1, -1]:.2f}"
            if len(t):  # The ambient readings on the first plot.
                ambient = zip(self.session.text_names, values[-1, len(self.names) :])
                ambient = [f"{name}  {value:.1f}" for name, value in ambient]
                if ambient:  # After the unit's reading, or if the plot is too narrow for that, on a
                    # line of their own, or on a line each.
                    for after_unit, between in (("    ", "    "), ("\n", "    "), ("\n", "\n")):
                        text = texts[0] + after_unit + between.join(ambient)
                        if all(self.fits(line) for line in text.split("\n")):
                            break
                    texts[0] = text
            for label, text in zip(self.labels, texts):
                label.setText(text)
        except Exception:  # Never let the plot stop the run.
            logging.exception("Hygrostat plot")
            self.session = None

    def fits(self, text):
        """Whether a line of text fits in the first plot, where its label is."""
        label = self.labels[0]
        width = QtGui.QFontMetricsF(label.textItem.font()).horizontalAdvance(text)
        return label.pos().x() + width + 10 < self.axes[0].getViewBox().width()

    def run_stop(self):
        self.update(force=True)
        self.session = None

    def hide(self):
        self.session = None
        self.widget.setVisible(False)


# -----------------------------------------------------


class Run_clock:
    # Class for displaying the run time.

    def __init__(self, axis):
        self.clock_text = pg.TextItem(text="")
        self.clock_text.setFont(QtGui.QFont("arial", 11, QtGui.QFont.Weight.Bold))
        axis.getViewBox().addItem(self.clock_text, ignoreBounds=True)
        self.clock_text.setParentItem(axis.getViewBox())
        self.clock_text.setPos(10, -5)
        self.recording_text = pg.TextItem(text="", color=(255, 0, 0))
        self.recording_text.setFont(QtGui.QFont("arial", 12, QtGui.QFont.Weight.Bold))
        axis.getViewBox().addItem(self.recording_text, ignoreBounds=True)
        self.recording_text.setParentItem(axis.getViewBox())
        self.recording_text.setPos(80, -5)

    def update(self, run_time):
        self.clock_text.setText(str(timedelta(seconds=run_time))[:7])

    def recording(self):
        self.recording_text.setText("Recording")

    def run_stop(self):
        self.clock_text.setText("")
        self.recording_text.setText("")


# --------------------------------------------------------------------------------
# Experiment plotter
# --------------------------------------------------------------------------------


class Experiment_plot(QtWidgets.QMainWindow):
    """Window for plotting data during experiment run where the plots of all subjects
    are displayed side by side, one column per subject in order of setup."""

    min_column_width = 400  # Columns narrower than this (pixels) on 2/3 of the screen: use the full screen.

    def __init__(self, parent=None):
        super(QtWidgets.QWidget, self).__init__(parent)
        self.setWindowTitle("Experiment plot")
        self.columns = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal, self)  # Drag a border to resize.
        self.columns.setChildrenCollapsible(False)
        self.setCentralWidget(self.columns)
        self.subject_plots = {}
        self.running_subjects = []
        self.update_turn = 0  # Which of the visible running subjects had its plots updated last.

    def setup_experiment(self, experiment):
        """Create task plotters in seperate columns for each subject."""
        subject_dict = experiment.subjects
        subjects = list(experiment.subjects.keys())
        subjects.sort(key=lambda s: experiment.subjects[s]["setup"])
        for subject in subjects:
            column = QtWidgets.QWidget()
            column_layout = QtWidgets.QVBoxLayout(column)
            column_layout.setContentsMargins(4, 4, 4, 4)
            title = QtWidgets.QLabel(f"{subject_dict[subject]['setup']} : {subject}")
            title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            title_font = title.font()
            title_font.setBold(True)
            title.setFont(title_font)
            self.subject_plots[subject] = Task_plot(column)
            column_layout.addWidget(title)
            column_layout.addWidget(self.subject_plots[subject])
            self.columns.addWidget(column)
        self.fit_to_screen()

    def fit_to_screen(self, side_window=None, side_min_width=0):
        """Size the window to the full height of the screen and 2/3 of its width, at the right
        of the screen, or to the full screen if the columns would otherwise be narrower than
        min_column_width, and give the columns equal widths.

        side_window: a window to show beside this one (e.g. the figure of a user API). It is put
        at the left of the screen with 1/3 of the screen's width, or if the columns would
        otherwise be narrower than min_column_width, with 1/4 of it but not less than
        side_min_width pixels (up to 1/3 of the screen), and this window gets the rest."""
        screen = self.parent().screen() if self.parent() else QtGui.QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        n_columns = max(1, self.columns.count())
        title_bar = 30  # Space left above a window for its title bar.
        top, height = area.top() + title_bar, area.height() - title_bar
        if side_window is None:
            width = area.width() * 2 // 3
            if width < n_columns * self.min_column_width:
                width = area.width()
        else:
            side_width = area.width() // 3
            if area.width() - side_width < n_columns * self.min_column_width:
                side_width = max(area.width() // 4, min(side_min_width, side_width))
            width = area.width() - side_width
            side_window.setGeometry(area.left(), top, side_width, height)
        self.setGeometry(area.right() + 1 - width, top, width, height)
        self.columns.setSizes([width] * n_columns)

    def set_state_machine(self, sm_info):
        """Provide the task plotters with the state machine info."""
        for subject_plot in self.subject_plots.values():
            subject_plot.set_state_machine(sm_info)

    def run_start(self, subject):
        self.subject_plots[subject].run_start(False)
        self.running_subjects.append(subject)

    def run_stop(self, subject):
        self.running_subjects.remove(subject)

    def close_experiment(self):
        """Remove and delete all subject plot columns."""
        for subject_plot in self.subject_plots.values():
            column = subject_plot.parent()
            column.setParent(None)
            column.deleteLater()
        self.subject_plots.clear()
        self.close()

    def update(self):
        """Update the plots of one running subject whose plots are visible, taking them in turn
        on successive calls so the time spent plotting does not grow with the number of subjects."""
        visible = [s for s in self.running_subjects if not self.subject_plots[s].visibleRegion().isEmpty()]
        if visible:
            self.update_turn = (self.update_turn + 1) % len(visible)
            self.subject_plots[visible[self.update_turn]].update()
