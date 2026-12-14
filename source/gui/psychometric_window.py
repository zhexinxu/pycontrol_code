"""One window for the online psychometric curves of all the animals of an experiment: a panel per
animal, stacked in order of setup, at the left of the screen beside the Experiment plot window.
Used by the online_psychometric_curve classes in api_classes.

The GUI makes one API object per animal, and reloads the API's module each time but not this one,
so what the animals share is kept here. An API object calls

    new_api(self)       in __init__,
    start(self)         in run_start, to get a panel in the window,
    changed(self)       when it has something new to draw,
    save(self, path)    to save its curves as a figure of its own,

and has a method draw_panel(ax) that draws its curves on the axes it is given, using plot_fit()
for psignifit's plot of a fit.

All drawing in the window is done here, on a timer in the GUI's thread: the GUI calls plot_update
every 10 ms, and may call run_stop from another thread (Stop all).
"""

import atexit
import threading

import matplotlib.pyplot as plt
import psignifit.psigniplot as psp
from matplotlib.figure import Figure

TITLE = "Online psychometric curves"
INTERVAL = 200  # ms between checks for panels to redraw.
MARGINS = dict(left=66, right=14, top=44, bottom=46)  # Pixels around each panel's axes.
MIN_AXES_WIDTH = 200  # Pixels. Beside the Experiment plot window, the window is kept wide enough for this.
TEXT_SIZE = 10  # Points, for titles and axis labels in the window. Titles are left-aligned to fit a narrow panel.

_lock = threading.RLock()
_batch = 0  # The API objects made before any of them starts a run belong to one experiment.
_started = False  # Whether an API object of the latest batch has started a run.
_fig = None
_fig_batch = None  # The batch whose panels are in the window.
_timer = None
_panels = []  # One dict per animal in the window: api, ax, setup, legend_width.
_dirty = []  # API objects whose panels are to be redrawn.
_reported = set()  # Errors already shown in the log.


def new_api(api):
    """Note which experiment the API object belongs to. Call from __init__."""
    global _batch, _started
    with _lock:
        if _started:  # A run has started since the last object was made: this is a new experiment.
            _batch += 1
            _started = False
        api.psychometric_batch = _batch


def start(api, legend_width=0):
    """Give the API object's animal a panel in the window, opening the window if it is not open
    and emptying it first if it shows an earlier experiment. Call from run_start.
    legend_width: pixels to keep free at the right of the axes, for a legend beside them."""
    global _started, _fig, _fig_batch, _timer
    try:
        with _lock:
            _started = True
        batch = getattr(api, "psychometric_batch", None)
        new_window = _fig is None or not plt.fignum_exists(_fig.number)
        new_batch = batch != _fig_batch
        if new_window:
            interactive = plt.isinteractive()
            plt.ioff()  # So that the window is not shown before it is in place.
            try:
                _fig = plt.figure(TITLE, facecolor="black")
            finally:
                if interactive:
                    plt.ion()
            _fig.canvas.mpl_connect("resize_event", _layout)
            if _timer is not None:
                _timer.stop()
            _timer = _fig.canvas.new_timer(interval=INTERVAL)
            _timer.add_callback(_refresh)
            _timer.start()
            for panel in _panels:  # The window was closed during the experiment: draw its panels again.
                panel["ax"] = None
        if new_batch:
            _fig.clear()
            del _panels[:]
            _fig_batch = batch
        panel = next((p for p in _panels if p["api"] is api), None)
        if panel is None:
            panel = dict(api=api, ax=None)
            _panels.append(panel)
        panel["setup"] = str(getattr(api.board.data_logger, "setup_ID", None) or "")
        panel["legend_width"] = legend_width
        _panels.sort(key=lambda p: p["setup"])  # As the columns of the Experiment plot window.
        if new_window or new_batch:
            _place()
        _layout()
        changed(api)
    except Exception as e:
        _report(api, "start()", e)


def changed(api):
    """The API object has something new to draw. Can be called from any thread."""
    with _lock:
        if not any(a is api for a in _dirty):
            _dirty.append(api)


def save(api, path, figsize=(8, 4.8), **margins):
    """Save the API object's curves as a figure of its own. The window is not used, so run_stop
    can call this whichever thread it runs in. margins: passed to Figure.subplots_adjust."""
    with _lock:  # One at a time.
        fig = Figure(figsize=figsize, facecolor="black")
        ax = fig.add_subplot()
        if margins:
            fig.subplots_adjust(**margins)
        api.draw_panel(ax)
        fig.savefig(path)


def plot_fit(result, ax, **kwargs):
    """psignifit's plot of a fitted psychometric function, on ax. psignifit sets the axis limits
    and labels through pyplot, i.e. on pyplot's current axes whichever axes it was given, so
    ax stands in for pyplot while it plots."""
    with _lock:
        pyplot = getattr(psp, "plt", plt)
        psp.plt = _Pyplot(ax)
        try:
            return psp.plot_psychometric_function(result, ax=ax, **kwargs)
        finally:
            psp.plt = pyplot


class _Pyplot:
    """What psignifit does to pyplot's current axes, done to ax instead (see plot_fit)."""

    def __init__(self, ax):
        self.ax = ax

    def gca(self):
        return self.ax

    def axis(self, *args, **kwargs):
        return self.ax.axis(*args, **kwargs)

    def xlabel(self, *args, **kwargs):
        return self.ax.set_xlabel(*args, **kwargs)

    def ylabel(self, *args, **kwargs):
        return self.ax.set_ylabel(*args, **kwargs)

    def xlim(self, *args, **kwargs):
        return self.ax.set_xlim(*args, **kwargs)

    def ylim(self, *args, **kwargs):
        return self.ax.set_ylim(*args, **kwargs)

    def __getattr__(self, name):  # Anything else is pyplot's own.
        return getattr(plt, name)


def _place():
    """In an experiment, put the window at the left of the screen, beside the Experiment plot
    window (which works out the sizes). Otherwise give it the size of a single figure."""
    try:
        from matplotlib.backends.qt_compat import QtWidgets

        window = _fig.canvas.manager.window
        plots = [w for w in QtWidgets.QApplication.topLevelWidgets() if getattr(w, "subject_plots", None)]
        if plots:
            legend_width = max(p["legend_width"] for p in _panels)
            min_width = MARGINS["left"] + MIN_AXES_WIDTH + legend_width + MARGINS["right"]
            plots[0].fit_to_screen(side_window=window, side_min_width=min_width)
        else:
            _fig.set_size_inches(8, 4.8, forward=True)
    except Exception:
        pass  # Not a Qt window, or a GUI without fit_to_screen: leave the window as it is.
    _fig.show(warn=False)


def _layout(event=None):
    """Stack the panels with equal heights and fixed margins around each panel's axes."""
    try:
        if _fig is None or not _panels:
            return
        width, height = _fig.canvas.get_width_height()
        right = MARGINS["right"] + max(p["legend_width"] for p in _panels)
        panel_height = height / len(_panels)
        w = max(width - MARGINS["left"] - right, 20) / width
        h = max(panel_height - MARGINS["top"] - MARGINS["bottom"], 20) / height
        for i, panel in enumerate(_panels):
            position = [MARGINS["left"] / width, 1 - ((i + 1) * panel_height - MARGINS["bottom"]) / height, w, h]
            if panel["ax"] is None:
                panel["ax"] = _fig.add_axes(position, label=f"panel {id(panel['api'])}")
                changed(panel["api"])
            else:
                panel["ax"].set_position(position)
        _fig.canvas.draw_idle()
    except Exception as e:
        _report(None, "the layout", e)


def _refresh():
    """Redraw the panels of the API objects that have something new. Called by the timer."""
    global _dirty
    try:
        if _fig is None or not plt.fignum_exists(_fig.number):  # The window was closed.
            _timer.stop()
            return
        with _lock:
            dirty, _dirty = _dirty, []
        redrawn = False
        for panel in _panels:
            if panel["ax"] is not None and any(a is panel["api"] for a in dirty):
                try:
                    ax = panel["ax"]
                    panel["api"].draw_panel(ax)
                    ax.title.set(fontsize=TEXT_SIZE, horizontalalignment="left", x=0)
                    ax.xaxis.label.set_fontsize(TEXT_SIZE)
                    ax.yaxis.label.set_fontsize(TEXT_SIZE)
                except Exception as e:
                    _report(panel["api"], "draw_panel()", e)
                redrawn = True
        if redrawn:
            _fig.canvas.draw_idle()
    except Exception as e:
        _report(None, "the redraw", e)


@atexit.register
def _stop_timer():
    """Let go of the timer before Python shuts down (matplotlib's cannot be deleted after that)."""
    global _timer
    if _timer is not None:
        _timer.stop()
        _timer = None


def _report(api, where, error):
    """A problem with the window must not stop a run: show it once in the log and carry on."""
    message = f"Online psychometric curves window: error in {where}: {error!r}"
    print(message)
    if message not in _reported:
        _reported.add(message)
        try:
            api.print_to_log("\n" + message)
        except Exception:
            pass
