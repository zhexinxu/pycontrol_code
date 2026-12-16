"""Run pyControl's real GUI through a whole experiment with simulated boards.

    python tests/simulated_experiment.py <out dir> <session.tsv> [<session.tsv> ...] [options]

Each simulated board replays a recorded session file as the bytes a pyboard sends (the framing of
source/pyControl/framework.py output_data), so pyControl's own Pycboard.process_data, data logger,
task plots, user API and hygrostat logger run unchanged. The task is the one named in the session
files and has to be in the tasks folder; with more subjects than session files, files are used
again. A simulated hygrostat Teensy stands in for the serial port of config/hygrostat.json, with
its thermistor connected to the first subject (--therm): the subjects come from the Experiments
tab's subjects table, in which that subject's Therm box is clicked.

The script presses the buttons a user would (Show plots, Start all, Stop all, Close exp.) and fills
in the total reward dialog. It prints what it finds, with PASS or FAIL for what it checks, and saves
pictures of the windows in <out dir>. Nothing is written into the checkout: data files go to
<out dir>/data and errors the GUI would put in ErrorLog.txt go to stderr. The exit status is 1 if a
check failed or an exception was not caught.

    # Three animals for 8 s at 30 times the recorded speed, drawn on a simulated 1920 x 1080 screen:
    python tests/simulated_experiment.py out a.tsv b.tsv c.tsv --speed 30 --seconds 8 --stub-fit --offscreen
    # One animal from the Run task tab, in real windows:
    python tests/simulated_experiment.py out a.tsv --run-task-tab
"""

import os
import sys
import ast
import json
import time
import types
import random
import logging
import argparse
import threading
import faulthandler

parser = argparse.ArgumentParser(
    description="Run pyControl's real GUI through a whole experiment with simulated boards."
)
parser.add_argument("out", help="folder for this run's data files, pictures and logs")
parser.add_argument(
    "sessions", nargs="+", help="recorded session .tsv files of one task; each simulated board replays one"
)
parser.add_argument("--subjects", type=int, default=0, help="number of subjects (default: one per session file)")
parser.add_argument(
    "--then", type=int, default=0, help="after closing, set up a second experiment with this many subjects"
)
parser.add_argument(
    "--speed", type=float, default=1.0, help="replay speed; teensy_sync events are thinned by the same factor"
)
parser.add_argument("--seconds", type=float, default=20.0, help="how long to let the run go before Stop all")
parser.add_argument("--start-offset", type=float, default=0.0, help="start the replay this many session seconds in")
parser.add_argument(
    "--offscreen",
    nargs="?",
    const="1920x1080",
    metavar="WxH",
    help="show no windows: draw on a simulated screen of this size (default 1920x1080)",
)
parser.add_argument(
    "--no-hygrostat", action="store_true", help="no simulated hygrostat Teensy: hygrostat logging is off"
)
parser.add_argument(
    "--plot", nargs="+", default=["RH", "flow", "therm"], help='hygrostat columns to plot (default: "RH flow therm")'
)
parser.add_argument(
    "--therm",
    type=int,
    default=1,
    help="the subject (1 = the first) whose Therm box is ticked: the thermistor is connected to it; 0 for none "
    "(default 1)",
)
parser.add_argument("--no-api", action="store_true", help="simulated boards do not declare api_class")
parser.add_argument("--stub-fit", action="store_true", help="stand-in psignifit so the final fit is instant")
parser.add_argument(
    "--stop",
    choices=["all", "each", "none"],
    default="all",
    help="'all': the Stop all button; 'each': every box's own Stop button; 'none': leave running, quit",
)
parser.add_argument("--hide-plots", action="store_true", help="do not press Show plots")
parser.add_argument(
    "--hold", type=float, default=0.0, help="keep the windows open this many seconds after the run stopped"
)
parser.add_argument("--close-curves", action="store_true", help="midway, close the psychometric curves window")
parser.add_argument(
    "--zorder", action="store_true", help="midway, check that the main window can come in front of the plot window"
)
parser.add_argument(
    "--xrange", type=float, default=0.0, help="zoom every subject's plots to the last this many seconds"
)
parser.add_argument(
    "--reward", default="1.25 0.8 -", help="what to enter per subject in the total reward dialog; - leaves a box empty"
)
parser.add_argument(
    "--reward-script",
    choices=["ok", "keys", "invalid", "cancel", "escape", "fail"],
    default="ok",
    help="how the dialog is used: boxes filled and OK clicked; typed with Enter after each; invalid entries first; "
    "Cancel (or Escape) first, then Close exp. again; two data files that cannot be written",
)
parser.add_argument(
    "--run-task-tab", action="store_true", help="run one animal from the Run task tab instead of an experiment"
)
parser.add_argument(
    "--no-subject", action="store_true", help="Run task tab: leave the subject empty (run not recorded)"
)
parser.add_argument(
    "--watchdog",
    type=float,
    default=0.0,
    help="dump every thread's stack and exit after this many seconds (default: the run's length plus a minute)",
)
args = parser.parse_args()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # The checkout.
OUT = os.path.abspath(args.out)
DATA_DIR = os.path.join(OUT, "data")
SESSION_FILES = [os.path.abspath(path) for path in args.sessions]
os.makedirs(OUT, exist_ok=True)
os.chdir(ROOT)  # As if pyControl_GUI.pyw in the checkout were the script.
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True  # No __pycache__ folders in the checkout.
sys.argv = sys.argv[:1]  # launch_GUI() hands sys.argv to Qt.
logging.basicConfig(level=logging.ERROR, stream=sys.stderr, format="LOGGED BY GUI: %(message)s")

if args.offscreen:
    try:
        width, height = (int(n) for n in args.offscreen.lower().split("x"))
        config = os.path.relpath(os.path.join(OUT, "screen.json"), ROOT)  # Relative: Qt splits the setting at colons.
    except ValueError:
        parser.error("--offscreen takes WIDTHxHEIGHT, and the output folder has to be on the checkout's drive")
    screen = {"name": "simulated", "x": 0, "y": 0, "width": width, "height": height}
    screen.update(logicalDpi=96, logicalBaseDpi=96, dpr=1)
    with open(os.path.join(OUT, "screen.json"), "w") as f:
        json.dump({"screens": [screen]}, f)
    os.environ["QT_QPA_PLATFORM"] = "offscreen:configfile=" + config

if args.stub_fit:
    import numpy as _np

    class _Result:
        def __init__(self, data):
            self.data = _np.asarray(data)
            self.parameter_estimate = {"threshold": 50.0, "width": 20.0, "lambda": 0.02, "gamma": 0.01, "eta": 1e-5}
            self.confidence_intervals = {"threshold": {"0.95": [40.0, 60.0]}}

        def threshold(self, p, unscaled=True):
            return 50.0 + 20.0 * (p - 0.5), [0.0, 0.0]

    def _plot(result, ax=None, line_color="k", data_color="b", estimate_type=None, plot_parameter=True, **kw):
        x = result.data[:, 0]
        ax.scatter(x, result.data[:, 1] / result.data[:, 2], color=data_color)
        ax.plot(x, _np.clip((x - 20) / 60, 0, 1), c=line_color)

    _ps = types.ModuleType("psignifit")
    _ps.psignifit = lambda data, **kw: _Result(data)
    _psp = types.ModuleType("psignifit.psigniplot")
    _psp.plot_psychometric_function = _plot
    _ps.psigniplot = _psp
    sys.modules["psignifit"] = _ps
    sys.modules["psignifit.psigniplot"] = _psp

import numpy as np
import serial
import pyqtgraph as pg
from pyqtgraph.Qt import QtGui, QtCore, QtWidgets

import source.gui.plotting as P
import source.gui.run_experiment_tab as RET
import source.gui.GUI_main as G
from source.gui.settings import VERSION, user_folder
from source.gui.configure_experiment_tab import Experiment
from source.communication import hygrostat_logger
from source.communication.pycboard import Pycboard, State_machine_info, _djb2_file
from source.communication.pyboard import PyboardError
from source.communication.data_logger import Data_logger


def session_info(path):
    """The info rows at the top of a session file."""
    info = {}
    try:
        with open(path, encoding="utf-8") as f:
            next(f)
            for line in f:
                _, rtype, subtype, content = line.rstrip("\n").split("\t", 3)
                if rtype != "info":
                    break
                info[subtype] = content
    except (OSError, ValueError, StopIteration):
        info = {}
    if "task_name" not in info or "subject_id" not in info:
        sys.exit(f"Not a readable pyControl session .tsv file: {path}")
    return info


INFO = [session_info(path) for path in SESSION_FILES]
TASKS = sorted({info["task_name"] for info in INFO})
if len(TASKS) > 1:
    sys.exit(f"The session files are of different tasks: {TASKS}")
TASK = TASKS[0]
N_SUBJECTS = args.subjects or len(SESSION_FILES)
ANIMALS = []  # (setup, subject, recorded session replayed by its board)
names = []
for i in range(max(N_SUBJECTS, args.then)):
    names.append(INFO[i % len(INFO)]["subject_id"])  # A session used again gets a subject of its own: X, X_2, ...
    subject = names[-1] if names.count(names[-1]) == 1 else f"{names[-1]}_{names.count(names[-1])}"
    ANIMALS.append((f"Rig{i + 1}", subject, SESSION_FILES[i % len(INFO)]))
THERM_SUBJECT = ANIMALS[args.therm - 1][1] if 1 <= args.therm <= len(ANIMALS) else None

# ----------------------------------------------------------------------------------------
# Simulated hygrostat Teensy (for source/communication/hygrostat_logger.py)
# ----------------------------------------------------------------------------------------

N_UNITS = 4
UNITS = {setup: i % N_UNITS for i, (setup, _, _) in enumerate(ANIMALS)}  # Setup: its hygrostat unit.
HEADER = ",".join(
    ["time", "therm", "dac"]
    + [f"RH{i}" for i in range(N_UNITS)]
    + [f"flow{i}" for i in range(N_UNITS)]
    + ["ambientTemp", "ambientRH", "beamCount", "sync"]
)
RH_LEVELS = [24, 30, 36, 42, 47, 53, 58, 64, 70, 76]
FLOWS = [0.1, 0.5, 1.0, 1.5, 2.0]  # L/min, as getFlowProcessValue() reports.


class FakeTeensy:
    """Prints a line like the firmware's every 2 ms of wall time and answers h with the header."""

    def __init__(self):
        self.t0 = time.time() - 5
        self.next_ms = int((time.time() - self.t0) * 1000) // 2 * 2
        self.out = bytearray()
        self.lock = threading.Lock()
        self.rh = [50.0] * N_UNITS
        self.flow = [1.0] * N_UNITS

    def line(self, t):
        for u in range(N_UNITS):
            k = int(t / 7000) + 3 * u
            self.rh[u] += (RH_LEVELS[(k * 7) % 10] - self.rh[u]) * 0.004
            self.flow[u] += (FLOWS[(k * 3) % 5] - self.flow[u]) * 0.02
        rh = [x + random.gauss(0, 0.15) for x in self.rh]
        flow = [x + random.gauss(0, 0.004) for x in self.flow]
        therm = int(500 + 60 * np.sin(t / 1000 * 2 * np.pi * 3.1) + random.gauss(0, 2))
        values = [t, therm, 1.65] + rh + flow + [23.4, 41.2, 0, random.randint(0, 1)]
        return ",".join(f"{v:.2f}" if isinstance(v, float) else str(v) for v in values) + "\r\n"

    def produce(self):
        now_ms = int((time.time() - self.t0) * 1000)
        with self.lock:
            while self.next_ms <= now_ms:
                self.out += self.line(self.next_ms).encode()
                self.next_ms += 2

    def receive(self, data):
        if b"h" in data:
            with self.lock:
                self.out += (HEADER + "\r\n").encode()


TEENSY = FakeTeensy()


class TeensySerial:
    def __init__(self, port, baudrate=9600, timeout=None):
        if port != "FAKE_TEENSY":
            raise serial.SerialException(f"could not open port {port}")
        self.timeout, self.is_open = timeout, True

    @property
    def in_waiting(self):
        TEENSY.produce()
        return len(TEENSY.out)

    def read(self, n=1):
        deadline = time.time() + self.timeout
        while True:
            TEENSY.produce()
            with TEENSY.lock:
                if TEENSY.out:
                    data = bytes(TEENSY.out[:n])
                    del TEENSY.out[:n]
                    return data
            if time.time() > deadline:
                return b""
            time.sleep(0.003)

    def write(self, data):
        TEENSY.receive(data)

    def reset_input_buffer(self):
        TEENSY.produce()
        with TEENSY.lock:
            TEENSY.out.clear()

    def close(self):
        self.is_open = False


if args.no_hygrostat:
    hygrostat_logger.CONFIG_PATH = os.path.join(OUT, "no_hygrostat.json")  # No such file: logging is off.
else:
    hygrostat_logger.CONFIG_PATH = os.path.join(OUT, "hygrostat.json")  # Not the checkout's own config and its port.
    with open(hygrostat_logger.CONFIG_PATH, "w") as f:
        json.dump({"port": "FAKE_TEENSY", "units": UNITS, "plot": args.plot}, f)
    hygrostat_logger.serial = types.SimpleNamespace(Serial=TeensySerial, SerialException=serial.SerialException)

# ----------------------------------------------------------------------------------------
# Simulated pyboards replaying recorded sessions
# ----------------------------------------------------------------------------------------

SUBTYPE_CHAR = {
    "event": {"input": "i", "timer": "t", "publish": "p", "user": "u", "api": "a", "sync": "s"},
    "variable": {"get": "g", "user_set": "s", "api_set": "a", "print": "p", "run_start": "t", "run_end": "e"},
    "print": {"task": "t", "api": "a", "user": "u", "trigger": "s"},
}
TYPE_BYTE = {"event": b"E", "state": b"S", "variable": b"V", "print": b"P"}


def frame(t_ms, type_byte, subtype_char, content):
    """One message as framework.output_data() sends it."""
    message = int(t_ms).to_bytes(4, "little") + type_byte + (subtype_char.encode() if subtype_char else b"_")
    message += str(content).encode() if content else b""
    return b"\x07" + (sum(message) & 0xFFFF).to_bytes(2, "little") + len(message).to_bytes(2, "little") + message


def task_declarations(path):
    """The states and events lists and api_class of a task file."""
    out = {}
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign):
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in ("states", "events"):
                out[target.id] = ast.literal_eval(node.value)
            elif isinstance(target, ast.Attribute) and target.attr == "api_class":
                out["api_class"] = ast.literal_eval(node.value)
    return out


TASK_PATH = os.path.join(user_folder("tasks"), TASK + ".py")
if not os.path.exists(TASK_PATH):
    sys.exit(f"The task of the session files is not in the tasks folder: {TASK_PATH}")
DECLARED = task_declarations(TASK_PATH)
STATES = {name: i + 1 for i, name in enumerate(DECLARED["states"])}
EVENTS = {name: i + 1 + len(STATES) for i, name in enumerate(DECLARED["events"])}
NAME2ID = {**STATES, **EVENTS}


class Replay:
    """The messages of a recorded session, timed against the wall clock."""

    def __init__(self, tsv, speed, start_offset):
        self.rows = []  # (session time in ms, type, subtype, content)
        self.run_start_vars = {}
        self.recorded_run_end = None
        n_sync = 0
        with open(tsv, encoding="utf-8") as f:
            next(f)
            for line in f:
                t, rtype, subtype, content = line.rstrip("\n").split("\t", 3)
                t_ms = round(float(t) * 1000)
                if rtype == "variable" and subtype == "run_start":
                    self.run_start_vars = json.loads(content)
                    continue
                if rtype == "variable" and subtype == "run_end":
                    self.recorded_run_end = content
                    continue
                if rtype not in TYPE_BYTE or t_ms < start_offset * 1000:
                    continue
                if rtype == "event" and content == "teensy_sync":
                    n_sync += 1
                    if speed > 1 and n_sync % round(speed):
                        continue
                self.rows.append((t_ms - round(start_offset * 1000), rtype, subtype, content))
        self.speed = speed
        self.started = None
        self.i = 0
        self.ended = False
        self.variables = dict(self.run_start_vars)
        self.n_trials_sent = 0
        self.received = bytearray()

    def start(self, variables):
        self.started = time.time()
        self.i = 0
        self.ended = False
        self.variables = dict(variables)
        self.first = frame(0, b"V", "t", json.dumps(variables))  # print_variables(when="t")

    def now_ms(self):
        return (time.time() - self.started) * 1000

    def due(self):
        """Bytes the board has sent since the last call."""
        if self.started is None or self.ended:
            return b""
        out = bytearray()
        if self.first:
            out += self.first
            self.first = None
        now = self.now_ms() * self.speed
        while self.i < len(self.rows) and self.rows[self.i][0] <= now:
            t_ms, rtype, subtype, content = self.rows[self.i]
            self.i += 1
            if rtype == "variable":
                self.variables.update(json.loads(content))
                self.n_trials_sent += subtype == "print"
            elif rtype in ("state", "event"):
                content = NAME2ID[content]
            out += frame(t_ms / self.speed, TYPE_BYTE[rtype], SUBTYPE_CHAR.get(rtype, {}).get(subtype, ""), content)
        if self.i >= len(self.rows):
            out += self.end()
        return bytes(out)

    def end(self):
        """What the framework sends when its run ends: the variables, the stop message, then the REPL's
        end of output. At ITI entry the task has already reset the flag and drawn the next stimulus."""
        self.ended = True
        t = self.now_ms()
        variables = dict(self.variables, early_err_flag=False)
        return frame(t, b"V", "e", json.dumps(variables)) + frame(t, b"X", "", "") + b"\x04" + b"\x04>"


class FakeSerial:
    def __init__(self, replay):
        self.replay = replay
        self.buffer = bytearray()

    @property
    def in_waiting(self):
        self.buffer += self.replay.due()
        return len(self.buffer)

    def read(self, n=1):
        data = bytes(self.buffer[:n])
        del self.buffer[:n]
        return data

    def write(self, data):
        if data == b"\x03":  # Stop signal.
            self.buffer += self.replay.due()
            if not self.replay.ended:
                self.buffer += self.replay.end()
        else:
            self.replay.received += data

    def reset_input_buffer(self):
        self.buffer.clear()

    def close(self):
        pass


REPLAYS = {}  # {serial port: Replay}


class FakeBoard(Pycboard):
    """pyControl's Pycboard with the parts that talk to the pyboard's REPL replaced."""

    def __init__(self, serial_port, baudrate=115200, verbose=True, print_func=print, data_consumers=None):
        self.serial_port = serial_port
        self.print = print_func
        self.data_logger = Data_logger(board=self, print_func=print_func)
        self.data_consumers = data_consumers
        self.status = {"serial": True, "framework": True, "usb_mode": "VCP"}
        self.device_files_on_pyboard = {}
        self.replay = REPLAYS[serial_port]
        self.serial = FakeSerial(self.replay)
        self.framework_running = False
        self.framework_version = VERSION
        self.micropython_version = 1.222
        self.timestamp = 0
        time.sleep(0.2)
        self.print("\nMicropython version: {}".format(self.micropython_version))
        self.print(f"Framework version: {self.framework_version}")

    def reset(self):
        self.framework_running = False
        self.data_logger.reset()

    def gc_collect(self):
        pass

    def setup_state_machine(self, sm_name, sm_dir=None, uploaded=False):
        self.reset()
        sm_path = os.path.join(user_folder("tasks"), sm_name + ".py")
        self.print("\nTransferring state machine {} to pyboard. ".format(sm_name), end="")
        time.sleep(0.3)
        variables = dict(self.replay.run_start_vars, subject_id="")
        for name in ("n_total_trials", "n_correct_trials", "n_early_errors", "n_rewards"):
            if name in variables:
                variables[name] = 0
        if "api_class" in DECLARED and not args.no_api:
            variables = {"api_class": DECLARED["api_class"], **variables}
        self.print("OK")
        self.sm_info = State_machine_info(
            name=sm_name,
            task_hash=_djb2_file(sm_path),
            states=dict(STATES),
            events=dict(EVENTS),
            ID2name={ID: name for name, ID in NAME2ID.items()},
            analog_inputs={},
            variables=variables,
            framework_version=self.framework_version,
            micropython_version=self.micropython_version,
        )
        self.data_logger.reset()
        self.timestamp = 0

    def start_framework(self, data_output=True):
        self.serial.reset_input_buffer()
        self.last_message_time = time.time()
        self.timestamp = 0
        self.replay.start(self.sm_info.variables)
        self.framework_running = True

    def set_variable(self, v_name, v_value, source="s"):
        if v_name not in self.sm_info.variables:
            raise PyboardError("Invalid variable name: {}".format(v_name))
        if self.framework_running:
            self.send_serial_data(repr((v_name, v_value)), "V", source)
            return None
        self.sm_info.variables[v_name] = v_value
        return True

    def get_variable(self, v_name):
        if v_name not in self.sm_info.variables:
            raise PyboardError("Invalid variable name: {}".format(v_name))
        return None if self.framework_running else self.sm_info.variables[v_name]


RET.Pycboard = FakeBoard
import source.gui.run_task_tab as RTT

RTT.Pycboard = FakeBoard

# ----------------------------------------------------------------------------------------
# Timing probes
# ----------------------------------------------------------------------------------------

repeat_stops = []  # stop_task calls for a subject that had already stopped.
_stop_task = RET.Subjectbox.stop_task


def counted_stop(self):
    if self.state == "post_run":
        repeat_stops.append(self.subject)
    return _stop_task(self)


RET.Subjectbox.stop_task = counted_stop

tick_starts, tick_durations, plot_durations, task_plot_calls = [], [], [], {}
_tick = RET.Run_experiment_tab.plot_update
_plot = P.Experiment_plot.update
_task_update = P.Task_plot.update


def timed_tick(self):
    t0 = time.perf_counter()
    tick_starts.append(t0)
    _tick(self)
    tick_durations.append(time.perf_counter() - t0)


def timed_plot(self):
    t0 = time.perf_counter()
    _plot(self)
    plot_durations.append(time.perf_counter() - t0)


def counted_task_update(self):
    task_plot_calls.setdefault(id(self), []).append(time.perf_counter())
    _task_update(self)


_run_tick = RTT.Run_task_tab.plot_update


def timed_run_tick(self):
    t0 = time.perf_counter()
    tick_starts.append(t0)
    _run_tick(self)
    tick_durations.append(time.perf_counter() - t0)


RTT.Run_task_tab.plot_update = timed_run_tick
RET.Run_experiment_tab.plot_update = timed_tick
P.Experiment_plot.update = timed_plot
P.Task_plot.update = counted_task_update

heartbeat = []


def pct(values, q):
    return float(np.percentile(values, q)) if len(values) else float("nan")


# ----------------------------------------------------------------------------------------
# Scenario
# ----------------------------------------------------------------------------------------

SKIPPED = ("\tevent\t", "\tstate\t", "\t\t\t")  # Log lines left out of the printout.
errors = []  # Exceptions that nothing caught.
failed = []  # Checks that did not come out as expected.
orig_exec = QtWidgets.QApplication.exec


def check(ok, text, indent=3):
    print(f"{' ' * indent}{'PASS' if ok else 'FAIL'}  {text}")
    if not ok:
        failed.append(text)


def save(widget, name):
    path = os.path.join(OUT, name)
    pixmap = widget.grab()
    if pixmap.width() > 1920:  # Retina screen: keep the files small.
        pixmap = pixmap.scaledToWidth(1920, QtCore.Qt.TransformationMode.SmoothTransformation)
    ok = pixmap.save(path)
    print(f"   saved {name}: {ok} ({widget.width()} x {widget.height()})")


def experiment(n, gui):
    animals = ANIMALS[:n]
    for setup, subject, tsv in animals:
        REPLAYS[f"FAKE:{setup}"] = Replay(tsv, args.speed, args.start_offset)
    return Experiment(
        name="simulated",
        task=TASK,
        hardware_test="no hardware test",
        data_dir=DATA_DIR,
        subjects=subjects_from_table(gui, animals),
        variables=[],
        subset_warning=False,
    )


def subjects_from_table(gui, animals):
    """The subjects as the Experiments tab's subjects table gives them after it was filled the way loading an
    experiment file fills it and the Therm box of THERM_SUBJECT was clicked. Checks on the way that at most one
    Therm box stays ticked and that an experiment saved before the Therm column existed reads back unchanged."""
    cfg = gui.configure_experiment_tab
    cfg.experiment_enable(True)  # As after an experiment is loaded: the table takes clicks.
    table = cfg.subjects_table
    table.all_setups = {setup for setup, _, _ in animals}
    saved = {subject: {"setup": setup, "run": True} for setup, subject, _ in reversed(animals)}

    def ticked():
        return [table.item(row, 2).text() for row in range(table.num_subjects) if table.cellWidget(row, 3).isChecked()]

    def click(subject):
        row = [table.item(row, 2).text() for row in range(table.num_subjects)].index(subject)
        table.cellWidget(row, 3).checkbox.click()
        return ticked()

    table.set_from_dict(saved)
    check(table.get_subjects_dict() == saved and not ticked(),
          f"subjects table from an experiment saved without Therm: reads back unchanged "
          f"{table.get_subjects_dict() == saved}, Therm ticked {ticked()}")
    clicks = [click(subject) for subject in saved] + [click(list(saved)[-1])]  # Each in turn, then the last again.
    check(clicks == [[subject] for subject in saved] + [[]],
          f"Therm boxes ticked after clicking each subject's in turn, then the last one again: {clicks}")
    if len(saved) > 1:  # A file with two subjects marked therm (edited by hand): the last one stays ticked.
        table.set_from_dict({**saved, **{s: dict(saved[s], therm=True) for s in list(saved)[:2]}})
        check(ticked() == [list(saved)[1]], f"loaded with two subjects marked therm: Therm ticked {ticked()}")
    table.set_from_dict(saved)
    if THERM_SUBJECT in saved:
        click(THERM_SUBJECT)
    subjects = table.get_subjects_dict(filtered=True)
    expected = {s: dict(e, therm=True) if s == THERM_SUBJECT else e for s, e in saved.items()}
    check(subjects == expected, f"Therm of {THERM_SUBJECT} clicked: subjects {subjects}")
    save(cfg, "configure_tab.png")
    return subjects


def describe_curves(name):
    """Every matplotlib window: where it is, its panels, and a picture of it."""
    import matplotlib.pyplot as plt
    figs = [plt.figure(n) for n in plt.get_fignums()]
    print(f"   matplotlib windows open: {len(figs)}")
    for i, fig in enumerate(figs):
        window = fig.canvas.manager.window
        g, fg = window.geometry(), window.frameGeometry()
        cw, ch = fig.canvas.get_width_height()
        print(f"   window {i} {window.windowTitle()!r}: visible {window.isVisible()}, client {g.width()} x "
              f"{g.height()} at ({g.x()}, {g.y()}); "
              f"with frame {fg.width()} x {fg.height()} at ({fg.x()}, {fg.y()}); canvas {cw} x {ch}; {len(fig.axes)} "
              f"panels")
        for ax in fig.axes:
            b = ax.get_position()
            legend = ax.get_legend()
            print(f"      panel at x {b.x0 * cw:.0f}-{b.x1 * cw:.0f}, y from top "
                  f"{(1 - b.y1) * ch:.0f}-{(1 - b.y0) * ch:.0f}: "
                  f"title {ax.get_title()!r}, {len(ax.lines)} lines, {len(ax.collections)} collections, "
                  f"legend {[t.get_text() for t in legend.get_texts()] if legend else None}")
            print(f"         labels {ax.get_xlabel()!r} {ax.xaxis.label.get_fontsize():g} pt, {ax.get_ylabel()!r} "
                  f"{ax.yaxis.label.get_fontsize():g} pt, "
                  f"title {ax.title.get_fontsize():g} pt; xlim {tuple(round(float(v), 1) for v in ax.get_xlim())}, "
                  f"ylim {tuple(round(float(v), 2) for v in ax.get_ylim())}; "
                  f"top/right spines visible {ax.spines['top'].get_visible()}/{ax.spines['right'].get_visible()}")
        save(window, f"{name}_curves{i}.png")
    return figs


def describe_window(tab):
    plot = tab.experiment_plot
    screen = plot.screen().availableGeometry()
    g, fg = plot.geometry(), plot.frameGeometry()
    print(f"   screen available: {screen.width()} x {screen.height()} at ({screen.x()}, {screen.y()})")
    print(f"   plot window: visible {plot.isVisible()}, client {g.width()} x {g.height()} at ({g.x()}, {g.y()}); "
          f"with frame {fg.width()} x {fg.height()} at ({fg.x()}, {fg.y()}); "
          f"{100 * g.width() / screen.width():.0f}% of screen width")
    widths = [plot.columns.widget(i).width() for i in range(plot.columns.count())]
    titles = [plot.columns.widget(i).findChild(QtWidgets.QLabel).text() for i in range(plot.columns.count())]
    print(f"   columns: {plot.columns.count()}, widths {widths}, titles {titles}")
    main = tab.GUI_main.frameGeometry()
    print(f"   main window with frame: {main.width()} x {main.height()} at ({main.x()}, {main.y()}); "
          f"overlap with plot window: {max(0, main.right() - fg.left())} px")


def check_hygrostat_plots(task_plots, seconds_running):
    """Each subject's hygrostat panels ({subject: Task_plot}): therm, for the subject the thermistor is connected
    to only, as a scope (every line of the last 8 s on a fixed 0-1023 axis, labelled with the DAC voltage), the
    binned columns on the states plot's time axis."""
    for subject, task_plot in task_plots.items():
        hp = task_plot.hygrostat_plot
        expected = [name for name in args.plot if subject == THERM_SUBJECT or name not in ("therm", "dac")]
        names = hp.names if hp.widget.isVisibleTo(task_plot) else []
        if ("therm" in names) != ("therm" in expected):
            check(False, f"{subject}: hygrostat panels {names}, expected {expected}")
            continue
        states_x = task_plot.states_plot.axis.getViewBox().viewRange()[0]
        binned = [name for name in names if name not in hp.scope]
        ranges = [hp.axes[hp.names.index(name)].getViewBox().viewRange()[0] for name in binned]
        off = [max(abs(a - b) for a, b in zip(x, states_x)) for x in ranges]  # Seconds.
        linked = [d < 1e-6 for d in off]  # Linked views can differ in the last bits of their ranges.
        check(len(names) == len(expected) and all(linked),
              f"{subject} panels {names} for {expected}; {binned} on the states plot's time axis "
              f"({states_x[0]:.1f} to {states_x[1]:.1f} s): {linked}, off by at most {max(off, default=0):.1g} s")
        if "therm" not in names:
            continue
        i = hp.names.index("therm")
        (x0, x1), (y0, y1) = hp.axes[i].getViewBox().viewRange()
        x, y = hp.curves[i].xData, hp.curves[i].yData
        n = 0 if x is None else len(x)
        first, last = (x.min(), x.max()) if n else (np.nan, np.nan)
        step = 1000 * np.median(np.diff(x)) if n > 1 else np.nan
        swing = y.max() - y.min() if n else np.nan  # The simulated Teensy's therm: 500 + 60 sin(3.1 Hz) + noise.
        label = hp.labels[i].textItem.toPlainText()
        enough = n >= 0.8 * 500 * min(8, seconds_running - 1)
        check(abs(x0 + 8) < 1e-6 and abs(x1) < 1e-6 and abs(y0 + 30.69) < 0.01 and abs(y1 - 1053.69) < 0.01
              and enough and first >= -8.01 and last <= 0.05 and abs(step - 2) < 0.2 and 100 < swing < 160
              and label.startswith("therm  ") and label.endswith("    dac  1.65"),
              f"{subject} therm scope: view x {x0:.2f} to {x1:.2f} s, y {y0:.1f} to {y1:.1f}; {n} lines from "
              f"{first:.2f} to {last:.3f} s, one per {step:.2f} ms, swing {swing:.0f} counts; label {label!r}")


def check_hygrostat_files(runs):
    """Each run's _serialdata.txt ({subject: (setup, pyControl data file, run log)}): the columns shared by all
    units and its unit's, with the thermistor's (therm, dac) only for the subject it is connected to, which the
    run log says; no column is reported missing."""
    for subject, (setup, data_file, log) in runs.items():
        connected = subject == THERM_SUBJECT
        unit = UNITS[setup]
        expected = ["time"] + (["therm", "dac"] if connected else []) + [f"RH{unit}", f"flow{unit}"]
        expected += ["ambientTemp", "ambientRH", "beamCount", "sync"]
        path = os.path.splitext(data_file)[0] + "_serialdata.txt"
        with open(path, encoding="ascii") as f:
            header = f.readline().rstrip("\n").split(",")
            rows = [line.rstrip("\n").split(",") for line in f]
        widths = sorted({len(row) for row in rows})
        therm = "-"
        if connected and header[1:3] == ["therm", "dac"] and widths == [len(header)]:
            counts = np.array([float(row[1]) for row in rows])
            therm = f"{counts.min():.0f}-{counts.max():.0f} counts, dac {sorted({row[2] for row in rows})}"
            readings = 400 < counts.min() and counts.max() < 600 and therm.endswith("['1.65']")
        else:
            readings = not connected
        said = "; thermistor connected" in log
        check(header == expected and widths == [len(expected)] and len(rows) > 1000 and readings
              and said == connected and "no such column" not in log,
              f"{subject} {os.path.basename(path)}: {','.join(header)}; {len(rows)} lines of {widths} fields; therm "
              f"{therm}; log says thermistor connected: {said}")


def scenario(app, gui):
    tab = gui.run_experiment_tab
    gui.setups_tab.get_port = lambda setup_name: f"FAKE:{setup_name}"  # No setups are saved on this computer.
    state = {"n": N_SUBJECTS, "round": 1}
    old_hook = sys.excepthook

    def hook(ex_type, ex_value, ex_traceback):
        errors.append(f"{ex_type.__name__}: {ex_value}")
        old_hook(ex_type, ex_value, ex_traceback)

    sys.excepthook = hook
    beat = QtCore.QTimer()
    beat.timeout.connect(lambda: heartbeat.append(time.perf_counter()))
    beat.start(10)
    gui._beat = beat

    def setup():
        print(f"\n=== experiment with {state['n']} subjects (round {state['round']})")
        gui.tab_widget.setCurrentIndex(1)
        ex = experiment(state["n"], gui)
        t0 = time.time()
        tab.setup_experiment(ex)
        print(f"   setup_experiment returned after {time.time() - t0:.1f} s; setup failed: "
              f"{[b.setup_failed for b in tab.subjectboxes]}")
        print(f"   boxes: {[b.title() for b in tab.subjectboxes]}; APIs: "
              f"{[type(b.user_API).__name__ for b in tab.subjectboxes]}")
        print(f"   Show plots enabled: {tab.plots_button.isEnabled()}; plot window visible before the click: "
              f"{tab.experiment_plot.isVisible()}")
        if not args.hide_plots:
            tab.plots_button.click()
        QtCore.QTimer.singleShot(700, start)

    def start():
        describe_window(tab)
        save(tab.experiment_plot, f"r{state['round']}_plots_before_start.png")
        shown = []  # Nothing has run yet: closing the experiment would not ask for the rewards.

        def unexpected():
            if reward_dialog():
                shown.append(1)
                reward_dialog().reject()

        QtCore.QTimer.singleShot(200, unexpected)
        result = tab.save_total_rewards()
        check(result is True and not shown, f"before any run: save_total_rewards() returns {result}, dialog shown: "
                                            f"{bool(shown)}")
        tick_starts.clear(), tick_durations.clear(), plot_durations.clear(), task_plot_calls.clear(), heartbeat.clear()
        print(f"   pressing {tab.startstopclose_all_button.text()!r}")
        tab.startstopclose_all_button.click()
        state["t_start"] = time.time()
        if args.xrange:
            for subject_plot in tab.experiment_plot.subject_plots.values():
                subject_plot.states_plot.axis.setXRange(-args.xrange, 0, padding=0)
        if state["round"] == 1:
            QtCore.QTimer.singleShot(int(args.seconds * 500), midway)
            QtCore.QTimer.singleShot(int(args.seconds * 1000), stop)
        else:
            QtCore.QTimer.singleShot(4000, stop)

    def figures():
        import matplotlib.pyplot as plt
        return [plt.figure(n) for n in plt.get_fignums()]

    def midway():
        print(f"   {time.time() - state['t_start']:.1f} s into the run: status "
              f"{[b.status_text.text() for b in tab.subjectboxes]}")
        save(tab.experiment_plot, f"r{state['round']}_plots_midway.png")
        if args.zorder:
            zorder()
        if args.close_curves:
            import matplotlib.pyplot as plt
            for n in plt.get_fignums():
                plt.figure(n).canvas.manager.window.close()
            print(f"   closed the matplotlib windows; open now: {len(plt.get_fignums())}")

    def zorder():
        plot = tab.experiment_plot
        both = gui.geometry().intersected(plot.geometry())
        if both.isEmpty():
            return print("   z-order: the two windows do not overlap")
        point = both.center()
        handles = {"plot window": plot.windowHandle(), "main window": gui.windowHandle()}

        def front():
            w = QtGui.QGuiApplication.topLevelAt(point)
            names = [n for n, h in handles.items() if w is not None and h == w]
            return names[0] if names else repr(w)

        parent = plot.windowHandle().transientParent()
        print(f"   z-order: plot window type {plot.windowType()}, transient parent is the main window: "
              f"{parent == gui.windowHandle()}")
        print(f"   z-order at ({point.x()}, {point.y()}), where they overlap: in front is the {front()}")

        def raise_main():
            gui.raise_()
            gui.activateWindow()
            QtCore.QTimer.singleShot(600, after_main)

        def after_main():
            print(f"   z-order after raising the main window: in front is the {front()}; active: "
                  f"{gui.isActiveWindow()}")
            plot.raise_()
            plot.activateWindow()
            QtCore.QTimer.singleShot(600, after_plot)

        def after_plot():
            print(f"   z-order after raising the plot window: in front is the {front()}; active: "
                  f"{plot.isActiveWindow()}")

        raise_main()

    def report_timing():
        gaps = np.diff(tick_starts) * 1000
        print(f"   plot_update ticks: {len(tick_starts)} in {tick_starts[-1] - tick_starts[0]:.1f} s; "
              f"interval median {pct(gaps, 50):.1f} ms, 95% {pct(gaps, 95):.1f}, max {gaps.max():.0f}")
        d = np.array(tick_durations) * 1000
        p = np.array(plot_durations) * 1000
        print(f"   time in plot_update per tick: median {pct(d, 50):.2f} ms, 95% {pct(d, 95):.2f}, max {d.max():.0f}; "
              f"of which experiment_plot.update: median {pct(p, 50):.2f} ms, 95% {pct(p, 95):.2f}, max {p.max():.0f}")
        rates = [len(c) / (c[-1] - c[0]) for c in task_plot_calls.values() if len(c) > 2]
        print(f"   Task_plot.update calls per second, per subject: {[round(r, 1) for r in rates]}")
        hb = np.diff(heartbeat) * 1000
        print(f"   10 ms heartbeat timer: median gap {pct(hb, 50):.1f} ms, 95% {pct(hb, 95):.1f}, 99% "
              f"{pct(hb, 99):.1f}, max {hb.max():.0f}")

    def stop():
        print(f"   {time.time() - state['t_start']:.1f} s into the run: status "
              f"{[b.status_text.text() for b in tab.subjectboxes]}, "
              f"trials sent {[b.board.replay.n_trials_sent for b in tab.subjectboxes]}")
        report_timing()
        if not args.no_hygrostat:
            check_hygrostat_plots(tab.experiment_plot.subject_plots, time.time() - state["t_start"])
        save(tab.experiment_plot, f"r{state['round']}_plots_running.png")
        save(gui, f"r{state['round']}_main_running.png")
        describe_curves(f"r{state['round']}_running")
        describe_window(tab)
        print(f"   API figures open: {len(figures())}, canvas "
              f"{type(figures()[0].canvas).__name__ if figures() else '-'}")
        if args.stop == "none":
            return QtCore.QTimer.singleShot(200, finish)
        t0 = time.time()
        if args.stop == "all":
            print(f"   pressing {tab.startstopclose_all_button.text()!r}")
            tab.startstopclose_all_button.click()
        else:
            for box in tab.subjectboxes:
                box.start_stop_button.click()
        print(f"   stopping took {time.time() - t0:.1f} s")
        QtCore.QTimer.singleShot(int(1000 * max(1.0, args.hold)), after_stop)

    def after_stop():
        print(f"   after stop: status {[b.status_text.text() for b in tab.subjectboxes]}; button "
              f"{tab.startstopclose_all_button.text()!r}; "
              f"update timer active {tab.plot_update_timer.isActive()}; running subjects "
              f"{tab.experiment_plot.running_subjects}")
        save(tab.experiment_plot, f"r{state['round']}_plots_stopped.png")
        describe_curves(f"r{state['round']}_final")
        for box in tab.subjectboxes:
            text = box.log_textbox.toPlainText()
            with open(os.path.join(OUT, f"r{state['round']}_log_{box.subject}.txt"), "w") as f:
                f.write(text)
            keep = [l for l in text.splitlines() if l.strip() and not any(k in l for k in SKIPPED)]
            print(f"   --- log of {box.title()} ({len(text.splitlines())} lines), lines that are not events/states:")
            for l in (keep if len(keep) <= 14 else keep[:6] + ["      ..."] + keep[-8:]):
                print("      " + l[:170])
        print("   files:", sorted(f for f in os.listdir(DATA_DIR) if not os.path.isdir(os.path.join(DATA_DIR, f))))
        if not args.no_hygrostat:
            check_hygrostat_files({
                box.subject: (box.setup_name, box.board.data_logger.file_path, box.log_textbox.toPlainText())
                for box in tab.subjectboxes
            })
        close_with_rewards()
        QtCore.QTimer.singleShot(500, after_close)

    # ---- Close exp. and the total reward dialog ----

    def reward_dialog():
        found = [w for w in app.topLevelWidgets() if type(w).__name__ == "Total_reward_dialog" and w.isVisible()]
        return found[0] if found else None

    def button(dialog, which):
        return dialog.buttons.button(getattr(QtWidgets.QDialogButtonBox.StandardButton, which))

    def reward_user(script, values):
        """What a user does in the dialog; runs in the dialog's own event loop."""
        from pyqtgraph.Qt import QtTest

        dialog = reward_dialog()
        if dialog is None:
            return check(False, "the total reward dialog is shown")
        r = state["round"]
        rows = [dialog.grid_layout.itemAtPosition(i, 0).widget().text() for i in range(len(dialog.volume_edits))]

        def focused():
            """The number of the box that has the focus."""
            focus = dialog.focusWidget()
            return dialog.volume_edits.index(focus) if focus in dialog.volume_edits else focus

        print(f"   total reward dialog: title {dialog.windowTitle()!r}, modal {dialog.isModal()}, size "
              f"{dialog.width()} x {dialog.height()}, "
              f"rows {rows}, focus on box {focused()}")
        print(f"      text: {dialog.label.text()!r}; buttons {[b.text() for b in dialog.buttons.buttons()]}")
        if script in ("cancel", "escape"):
            dialog.volume_edits[0].setText("9.9")  # Typed, then abandoned.
            save(dialog, f"r{r}_reward_dialog_{script}.png")
            if script == "cancel":
                button(dialog, "Cancel").click()
            else:
                QtTest.QTest.keyClick(dialog, QtCore.Qt.Key.Key_Escape)
            return check(not dialog.isVisible(), f"{script}: dialog still visible {dialog.isVisible()}", 6)
        if script == "invalid":
            for edit, text in zip(dialog.volume_edits, ["abc", "-3", "1000", "nan", "1.2.3"]):
                edit.setText(text)
            button(dialog, "Ok").click()
            marked = [bool(e.styleSheet()) for e in dialog.volume_edits]
            as_expected = marked == [bool(e.text()) for e in dialog.volume_edits] and focused() == 0
            check(dialog.isVisible() and as_expected,
                  f"invalid entries {[e.text() for e in dialog.volume_edits]} + OK: dialog still visible "
                  f"{dialog.isVisible()}, "
                  f"boxes marked {marked}, focus on box {focused()}", 6)
            save(dialog, f"r{r}_reward_dialog_invalid.png")
            dialog.volume_edits[0].setText("0.5")
            marked = [bool(e.styleSheet()) for e in dialog.volume_edits]
            check(not marked[0] and marked[1:] == [bool(e.text()) for e in dialog.volume_edits[1:]],
                  f"after retyping box 0: boxes marked {marked}", 6)
            for edit in dialog.volume_edits:
                edit.clear()
        if script == "keys":
            order = []
            for value in values:
                edit = dialog.focusWidget()
                order.append(dialog.volume_edits.index(edit) if edit in dialog.volume_edits else repr(edit))
                if value != "-":
                    QtTest.QTest.keyClicks(edit, value)
                QtTest.QTest.keyClick(edit, QtCore.Qt.Key.Key_Return)
                if not dialog.isVisible():
                    break
            check(dialog.isVisible() == ("-" in values) and order == list(range(len(order))),
                  f"typed with Enter after each: boxes in order {order}; texts "
                  f"{[e.text() for e in dialog.volume_edits]}; "
                  f"dialog still visible {dialog.isVisible()}, result {dialog.result()}", 6)
            if dialog.isVisible():  # A box was left empty: Enter does not close the dialog, OK does.
                print(f"      focus now on box {focused()}")
                save(dialog, f"r{r}_reward_dialog.png")
                button(dialog, "Ok").click()
            return
        for edit, value in zip(dialog.volume_edits, values):
            if value != "-":
                edit.setText(value)
        save(dialog, f"r{r}_reward_dialog.png")
        button(dialog, "Ok").click()
        check(not dialog.isVisible(), f"filled {[e.text() for e in dialog.volume_edits]} + OK: dialog still visible "
                                      f"{dialog.isVisible()}", 6)

    def press_close(script, values):
        QtCore.QTimer.singleShot(300, lambda: reward_user(script, values))
        t0 = time.time()
        tab.startstopclose_all_button.click()  # Returns once the dialog is closed.
        return time.time() - t0

    def close_with_rewards():
        boxes = list(tab.subjectboxes)
        values = (args.reward.split() + ["-"] * len(boxes))[: len(boxes)]
        paths = [box.board.data_logger.file_path for box in boxes]
        before = [open(p, "rb").read() for p in paths]
        marker = b"\tvariable\trun_end\t"
        if args.reward_script == "fail":
            # The first subject's file has been moved away and the second one's is read-only when OK is pressed.
            modes = [os.stat(p).st_mode for p in paths]
            os.rename(paths[0], paths[0] + ".moved")
            if len(paths) > 1:
                os.chmod(paths[1], 0o444)
            seen = []

            def warning_user():
                found = [w for w in app.topLevelWidgets() if isinstance(w, QtWidgets.QMessageBox) and w.isVisible()]
                if not found:
                    return print("      warning: NOT SHOWN")
                seen.append(found[0].text())
                print(f"      warning: title {found[0].windowTitle()!r}, modal {found[0].isModal()}, buttons "
                      f"{[b.text() for b in found[0].buttons()]}")
                for line in found[0].text().splitlines():
                    print("         | " + line.replace(OUT, "<out>"))
                save(found[0], f"r{state['round']}_reward_warning.png")
                found[0].buttons()[0].click()

            QtCore.QTimer.singleShot(1200, warning_user)
            press_close("ok", ["0.4"] * len(boxes))
            after = [open(p, "rb").read() if os.path.exists(p) else None for p in paths]
            still_open = len(tab.subjectboxes) == len(boxes) and gui.experiments_tab.currentWidget() is tab
            check(bool(seen) and still_open, f"after the failed save: warning shown {bool(seen)}, experiment still "
                                             f"open {still_open}, "
                  f"button {tab.startstopclose_all_button.text()!r}", 6)
            saved = [b', "total_reward_mL": 0.4}' in a for a in after[2:]]
            check(after[0] is None and (len(paths) < 2 or after[1] == before[1]) and all(saved),
                  f"files: first missing {after[0] is None}, second unchanged "
                  f"{len(paths) < 2 or after[1] == before[1]}, others hold 0.4: {saved}", 6)
            os.rename(paths[0] + ".moved", paths[0])
            for p, mode in zip(paths, modes):
                os.chmod(p, mode)
            check(open(paths[0], "rb").read() == before[0], "first file back and unchanged", 6)
            press_close("ok", values)
        elif args.reward_script in ("cancel", "escape"):
            press_close(args.reward_script, values)
            unchanged = all(open(p, "rb").read() == b for p, b in zip(paths, before))
            still_open = len(tab.subjectboxes) == len(boxes) and gui.experiments_tab.currentWidget() is tab
            check(still_open and unchanged, f"after {args.reward_script}: experiment still open {still_open}, button "
                  f"{tab.startstopclose_all_button.text()!r}, files unchanged {unchanged}", 6)
            press_close("ok", values)
        else:
            press_close(args.reward_script, values)
        check(not tab.subjectboxes, f"after the dialog: boxes left {len(tab.subjectboxes)}")
        for box, value, path, old in zip(boxes, values, paths, before):
            new = open(path, "rb").read()
            if value == "-":
                ok, what = new == old, "file unchanged"
            else:
                start = old.rfind(marker) + len(marker)
                end = old.find(b"\n", start)
                field = b', "total_reward_mL": ' + repr(abs(float(value.replace(",", ".")))).encode()
                ok = new == old[: end - 1] + field + old[end - 1 :]
                what = f"only {field.decode()!r} inserted before the bracket of run_end"
            tail = new[new.rfind(marker) :].decode()
            check(ok, f"{box.subject} entered {value!r}: {what}; file ends: ...{tail[-95:]!r}", 6)

    def after_close():
        plot = tab.experiment_plot
        back = gui.experiments_tab.currentWidget() is gui.configure_experiment_tab
        closed = not plot.isVisible() and not plot.columns.count() and not plot.subject_plots and not tab.subjectboxes
        check(back and closed,
              f"after Close exp.: plot window visible {plot.isVisible()}, columns left {plot.columns.count()}, "
              f"subject_plots {len(plot.subject_plots)}, boxes {len(tab.subjectboxes)}, back on configure tab {back}")
        for name in sorted(os.listdir(DATA_DIR)):  # Next round starts with an empty folder listing.
            if not os.path.isdir(os.path.join(DATA_DIR, name)):
                os.rename(os.path.join(DATA_DIR, name), os.path.join(OUT, f"r{state['round']}_{name}"))
        if args.then and state["round"] == 1:
            state.update(n=args.then, round=2)
            return QtCore.QTimer.singleShot(300, setup)
        finish()

    def finish():
        print("\nuncaught exceptions:", errors if errors else "none")
        print("repeat stop_task calls:", repeat_stops if repeat_stops else "none")
        for box in tab.subjectboxes:  # --stop none: stop the hygrostat reader threads.
            if box.hygrostat:
                box.hygrostat.stop()
        app.quit()

    QtCore.QTimer.singleShot(400, setup)


def run_task_scenario(app, gui):
    """One animal from the Run task tab: connect, upload, record, stop."""
    tab = gui.run_task_tab
    gui.setups_tab.get_port = lambda setup_name: f"FAKE:{setup_name}"
    setup, subject, tsv = ANIMALS[0]
    REPLAYS[f"FAKE:{setup}"] = Replay(tsv, args.speed, args.start_offset)
    os.makedirs(DATA_DIR, exist_ok=True)
    old_hook = sys.excepthook

    def hook(ex_type, ex_value, ex_traceback):
        errors.append(f"{ex_type.__name__}: {ex_value}")
        old_hook(ex_type, ex_value, ex_traceback)

    sys.excepthook = hook

    def figures():
        import matplotlib.pyplot as plt
        return [plt.figure(n) for n in plt.get_fignums()]

    def begin():
        print("\n=== Run task tab, one animal")
        tab.board_select.clear()
        tab.board_select.addItems([setup])
        tab.connect()
        print(f"   connected: {tab.connected}; task box enabled: {tab.task_groupbox.isEnabled()}")
        tab.task_select.setText(TASK)
        tab.upload_button.click()
        print(f"   uploaded: {tab.uploaded}; API: {type(tab.user_API).__name__}; start enabled: "
              f"{tab.start_button.isEnabled()}")
        tab.data_dir_text.setText(DATA_DIR)
        tab.subject_text.setText("" if args.no_subject else subject)
        if subject == THERM_SUBJECT:
            tab.therm_checkbox.click()
        print(f"   Therm ticked: {tab.therm_checkbox.isChecked()}")
        tab.start_button.click()
        check(tab.running, f"running: {tab.running}; start button was {tab.start_button.text()!r}; hygrostat session: "
                           f"{tab.hygrostat is not None}")
        if args.xrange:
            tab.task_plot.states_plot.axis.setXRange(-args.xrange, 0, padding=0)
        tick_starts.clear(), tick_durations.clear()
        QtCore.QTimer.singleShot(int(args.seconds * 1000), stop)

    def stop():
        gaps = np.diff(tick_starts) * 1000
        d = np.array(tick_durations) * 1000
        print(f"   plot_update ticks: {len(tick_starts)}; interval median {pct(gaps, 50):.1f} ms, 95% "
              f"{pct(gaps, 95):.1f}; "
              f"time per tick median {pct(d, 50):.2f} ms, 95% {pct(d, 95):.2f}, max {d.max():.0f}")
        print(f"   trials sent: {tab.board.replay.n_trials_sent}; API figures: {len(figures())}")
        if not args.no_hygrostat:
            check_hygrostat_plots({subject: tab.task_plot}, args.seconds)
        save(gui, "runtab_running.png")
        describe_curves("runtab_running")
        t0 = time.time()
        tab.stop_button.click()
        check(not tab.running, f"stopping took {time.time() - t0:.1f} s; running: {tab.running}; start enabled: "
                               f"{tab.start_button.isEnabled()}")
        QtCore.QTimer.singleShot(800, after_stop)

    def after_stop():
        save(gui, "runtab_stopped.png")
        describe_curves("runtab_final")
        text = tab.log_textbox.toPlainText()
        with open(os.path.join(OUT, "runtab_log.txt"), "w") as f:
            f.write(text)
        keep = [l for l in text.splitlines() if l.strip() and not any(k in l for k in SKIPPED)]
        print(f"   --- log ({len(text.splitlines())} lines), lines that are not events/states:")
        for l in (keep if len(keep) <= 16 else keep[:8] + ["      ..."] + keep[-8:]):
            print("      " + l[:170])
        print("   files:", sorted(f for f in os.listdir(DATA_DIR) if not os.path.isdir(os.path.join(DATA_DIR, f))))
        if not (args.no_hygrostat or args.no_subject):
            check_hygrostat_files({subject: (setup, tab.board.data_logger.file_path, text)})
        print("\nuncaught exceptions:", errors if errors else "none")
        print("repeat stop_task calls:", repeat_stops if repeat_stops else "none")
        tab.disconnect()
        app.quit()

    QtCore.QTimer.singleShot(400, begin)


def patched_exec(*a):
    app = QtWidgets.QApplication.instance()
    gui = [w for w in app.topLevelWidgets() if isinstance(w, G.GUI_main)][0]
    print(f"platform {app.platformName()}, Qt {QtCore.qVersion()}, pyqtgraph {pg.__version__}, python "
          f"{sys.version.split()[0]}")
    (run_task_scenario if args.run_task_tab else scenario)(app, gui)
    return orig_exec()


QtWidgets.QApplication.exec = staticmethod(patched_exec)


def give_up():
    print("WATCHDOG: still running, stacks of all threads follow", flush=True)
    faulthandler.dump_traceback(all_threads=True)
    os._exit(3)


watchdog = threading.Timer(args.watchdog or args.seconds + args.hold + (90 if args.then else 60), give_up)
watchdog.daemon = True
watchdog.start()
try:
    G.launch_GUI()
except SystemExit:
    pass
watchdog.cancel()
print("checks failed:", failed if failed else "none")
sys.exit(1 if failed or errors else 0)
