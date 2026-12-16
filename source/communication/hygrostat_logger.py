"""Log and plot the hygrostat Teensy's serial output during pyControl runs.

The hygrostat Teensy runs one unit per rig and prints a CSV line with every unit's readings every
2 ms (time,therm,dac,RH0,...,flow0,...,ambientTemp,ambientRH,beamCount,sync). Each setup's pyboard
is wired to one of the Teensy's UARTs, which fixes the unit it drives, so config/hygrostat.json
names the Teensy's serial port and each setup's unit:

    {
        "port": "/dev/tty.usbmodem189645101",
        "units": {"Rig1": 0, "Rig2": 1, "Rig3": 2, "Rig4": 3},
        "plot": ["RH", "flow"]
    }

Without that file nothing changes. With it, while a run on a listed setup is going (started from
the Run task tab, or with Start / Start all in the Experiments tab), the Teensy's lines are saved
next to the run's pyControl data file, keeping the columns shared by all units and the columns of
the setup's unit, in the format the recording notebooks write:

    <subject>-<start time>_serialdata.txt   e.g. time,therm,dac,RH2,flow2,ambientTemp,ambientRH,beamCount,sync
    <subject>-<start time>_serialclock.csv  teensy_time,host_time: the promptest of every 250 lines

`time` is the Teensy's clock (ms) and host_time is the computer's (time.time(), s). The Teensy's
random sync bit also goes to the pyboard (teensy_sync events), which aligns the lines with the
session's events. The thermistor's columns (therm, and dac, its amplifier's DAC voltage) are kept
only for the subject the thermistor is connected to, ticked under Therm in the Experiments tab's
subjects table or in the Run task tab; the other subjects' files go without them
(time,RH0,flow0,...). "plot" lists the columns drawn under the task plots: "RH" and "flow" stand
for the unit's own columns (RH2, flow2), other names such as "therm" are used as they are. Columns
are drawn as 20 ms means on the task plots' time axis, except "therm", which is drawn the way the
recording notebook (hygro_therm.ipynb) draws it: every line of the last 8 s on a fixed 0-1023 axis,
with the DAC voltage next to its latest reading.

Only one program should read the Teensy's port: two readers each get only part of the lines.
"""

import os
import re
import json
import time
import threading
import numpy as np
import serial

CONFIG_PATH = os.path.join("config", "hygrostat.json")
BAUDRATE = 115200
# Seconds to wait for the Teensy to send its header. The Teensy prints nothing for about 0.9 s
# after each setup's pyboard resets its unit, which they all do when an experiment is loaded
# (3.6 s for 4 setups), so a run started straight after loading has to wait that out.
HEADER_TIMEOUT = 6
HEADER_RETRY = 10  # Seconds after a header did not arrive before the Teensy is asked again.
CLOCK_EVERY = 250  # Lines per row of the serialclock file.
PLOT_BIN = 20  # Milliseconds of lines averaged into one plotted point.
PLOT_HISTORY = 600  # Seconds of plotted points kept.
# Columns drawn like hygro_therm.ipynb's oscilloscope (4000 lines at 500 Hz on a 0-1023 axis), with their
# y range: every line of the last SCOPE_SECONDS, on axes of their own.
SCOPE = {"therm": (0, 1023)}
SCOPE_SECONDS = 8
SCOPE_LINES = 8000  # Latest lines kept for the scopes: SCOPE_SECONDS at up to one line per ms.
THERM_COLUMNS = ("therm", "dac")  # Saved and plotted only for the subject the thermistor is connected to.
FLUSH_INTERVAL = 1  # Seconds between file flushes.

_readers = {}  # {serial port: _Reader}
_readers_lock = threading.Lock()
_no_header = {}  # {serial port: time its header last failed to arrive}


def start(setup_name, data_file_path, print_func, therm=False):
    """Start logging and plotting the hygrostat unit of setup_name for one run. data_file_path is the
    run's pyControl data file, or None if the run is not recorded (plot only). therm: whether the
    thermistor is connected to the run's subject; if not, its columns are neither saved nor plotted.
    Returns a Session, or None if config/hygrostat.json does not exist, does not list the setup or the
    Teensy can't be read. Never raises, so a problem here can't stop the run from starting."""
    if not os.path.exists(CONFIG_PATH):
        return None
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as config_file:
            config = json.load(config_file)
        if setup_name not in config["units"]:
            print_func(f"\nHygrostat: {setup_name} has no unit in {CONFIG_PATH}, not logged.")
            return None
        unit = int(config["units"][setup_name])
        port = config["port"]
        with _readers_lock:
            reader = _readers.get(port)
            if reader is None or reader.error:
                if time.time() - _no_header.get(port, -HEADER_RETRY) < HEADER_RETRY:
                    # A Teensy that does not answer must not hold up each run of a Start all in turn.
                    raise IOError(f"no header from {port} a moment ago, not asked again yet")
                reader = _readers[port] = _Reader(port)
            try:
                same_unit = any(s.unit == unit for s in reader.sessions)
                session = Session(reader, unit, data_file_path, config.get("plot", ["RH", "flow"]), therm)
            except Exception:
                _release(reader)
                raise
        if same_unit:
            print_func(f"\nHygrostat: unit {unit} is already being logged for another run.")
        if session.unknown_plot_names:
            print_func(f"\nHygrostat: not plotted, no such column: {', '.join(session.unknown_plot_names)}")
        saving = f"saving {os.path.basename(session.data_path)}" if session.data_path else "run not recorded"
        print_func(f"\nHygrostat unit {unit} ({port}): {saving}" + ("; thermistor connected" if therm else ""))
        return session
    except Exception as e:
        print_func(f"\nHygrostat: not logged ({type(e).__name__}: {e})")
        return None


class Session:
    """One run's share of the Teensy's lines: the shared columns and its unit's columns, without the
    thermistor's unless it is connected to the run's subject."""

    def __init__(self, reader, unit, data_file_path, plot_names, therm):
        self.reader = reader
        self.unit = unit
        header = reader.header
        units = [_unit_of(name) for name in header]
        if unit not in units:
            raise ValueError(f"the Teensy's header has no columns for unit {unit}: {','.join(header)}")
        left_out = () if therm else THERM_COLUMNS
        self.columns = [i for i, u in enumerate(units) if u in (None, unit) and header[i] not in left_out]
        self.plot_names = []  # Columns to plot.
        self.unknown_plot_names = []  # Names in "plot" that match no column.
        for name in plot_names:
            if name in left_out:
                continue
            for column in (f"{name}{unit}", name):
                if column in header:
                    self.plot_names.append(column)
                    break
            else:
                self.unknown_plot_names.append(name)
        self.scope = {name: SCOPE[name] for name in self.plot_names if name in SCOPE}  # Name: y range.
        self.scope_seconds = SCOPE_SECONDS
        self.dac_name = "dac" if self.scope and "dac" in header else None  # The thermistor amplifier's offset (V).
        self.text_names = [name for name in ("ambientTemp", "ambientRH") if name in header]
        self.n_lines = 0
        self.first_time = None  # Teensy time of the first and last line written (ms).
        self.last_time = None
        self.longest_gap = 0
        self.n_skipped = 0
        self.skipped_examples = []
        self.error = None
        self.data_path = self.data_file = self.clock_file = None
        if data_file_path:
            stem = os.path.splitext(data_file_path)[0]
            self.data_path = stem + "_serialdata.txt"
            self.data_file = open(self.data_path, "w", encoding="ascii", newline="\n")
            self.data_file.write(",".join(header[i] for i in self.columns) + "\n")
            self.clock_file = open(stem + "_serialclock.csv", "w", encoding="ascii", newline="\n")
            self.clock_file.write("teensy_time,host_time\n")
        self.clock_best = None  # (delay, teensy time, host time) of the promptest line since the last clock row.
        self.last_flush = time.time()
        reader.add(self)

    def plot_data(self):
        """Time relative to now (s) and the binned readings of the plotted columns then the
        ambient columns, one row per point."""
        return self.reader.recent(self.plot_names + self.text_names)

    def scope_data(self):
        """Time relative to now (s) and every line of the last scope_seconds: the scope columns, then
        the dac column if there is one."""
        names = list(self.scope) + ([self.dac_name] if self.dac_name else [])
        return self.reader.recent_lines(names, self.scope_seconds)

    def stop(self):
        """Stop logging for this run, close its files and return a summary for the run's log.
        Never raises."""
        try:
            with _readers_lock:
                self.reader.remove(self)
                _release(self.reader)
            for f in (self.data_file, self.clock_file):
                if f:
                    f.close()
            self.data_file = self.clock_file = None
            return self.summary()
        except Exception as e:
            return f"\nHygrostat: error while stopping the log ({type(e).__name__}: {e})"

    def summary(self):
        if self.n_lines:
            duration = (self.last_time - self.first_time) / 1000
            text = (
                f"\nHygrostat unit {self.unit}: {self.n_lines:,} lines over {duration:.0f} s, "
                f"one per {1000 * duration / max(self.n_lines - 1, 1):.2f} ms, longest gap {self.longest_gap} ms"
            )
        else:
            text = f"\nHygrostat unit {self.unit}: no lines received"
        if self.n_skipped:
            text += f"; {self.n_skipped} other lines skipped, e.g. {self.skipped_examples}"
        if self.reader.error:
            text += f"\nHygrostat: reading the Teensy stopped: {self.reader.error}"
        if self.error:
            text += f"\nHygrostat: writing the log stopped: {self.error}"
        if self.data_path:
            text += f"\nHygrostat: saved {os.path.basename(self.data_path)}"
        return text

    def add_lines(self, rows, skipped, host_time):
        """Called by the reader's thread with new lines: rows of (fields, Teensy time in ms) and
        lines that are not data (messages, garbled lines)."""
        if self.error:
            return
        try:
            for fields, t in rows:
                if self.last_time is None:
                    self.first_time = t
                else:
                    self.longest_gap = max(self.longest_gap, t - self.last_time)
                self.last_time = t
                self.n_lines += 1
                if self.data_file:
                    self.data_file.write(",".join([fields[i] for i in self.columns]) + "\n")
                    delay = host_time - t / 1000
                    if self.clock_best is None or delay < self.clock_best[0]:
                        self.clock_best = (delay, fields[0], host_time)
                    if self.n_lines % CLOCK_EVERY == 0:
                        self.clock_file.write(f"{self.clock_best[1]},{self.clock_best[2]:.6f}\n")
                        self.clock_best = None
            for text in skipped:
                self.n_skipped += 1
                if len(self.skipped_examples) < 3 and text[:60] not in self.skipped_examples:
                    self.skipped_examples.append(text[:60])
            if self.data_file and host_time - self.last_flush > FLUSH_INTERVAL:
                self.data_file.flush()
                self.clock_file.flush()
                self.last_flush = host_time
        except Exception as e:  # E.g. disk full: stop writing this run's log, keep the others going.
            self.error = f"{type(e).__name__}: {e}"


class _Reader:
    """Reads the Teensy's port on a background thread while any run is being logged, hands each
    session the new lines and keeps the readings binned for the plots."""

    def __init__(self, port):
        self.port = port
        self.serial = serial.Serial(port, BAUDRATE, timeout=0.1)
        try:
            self.header, self.buffer = self.read_header()
        except Exception:
            self.serial.close()
            raise
        self.n_columns = len(self.header)
        self.sessions = []
        self.error = None
        self.lock = threading.Lock()  # Guards sessions and the plot history.
        self.last_time = None  # Teensy time of the latest line (ms) and host time it arrived (s).
        self.last_host = None
        self.history = np.full((int(PLOT_HISTORY * 1000 / PLOT_BIN), self.n_columns), np.nan)
        self.n_points = 0
        self.latest = np.full((SCOPE_LINES, self.n_columns), np.nan)  # The latest lines, for the scopes.
        self.n_latest = 0
        self.bin = None
        self.bin_sum = None
        self.bin_n = 0
        self.running = True
        self.thread = threading.Thread(target=self.run, name=f"hygrostat {port}", daemon=True)
        self.thread.start()

    def read_header(self):
        """Ask the Teensy for its header (h) until it answers. Returns the column names and the
        bytes received after the header line."""
        self.serial.reset_input_buffer()
        buffer = b""
        next_ask = 0
        deadline = time.time() + HEADER_TIMEOUT
        while time.time() < deadline:
            if time.time() > next_ask:
                self.serial.write(b"h\n")
                next_ask = time.time() + 0.5
            lines = (buffer + self.serial.read(self.serial.in_waiting or 1)).split(b"\n")
            buffer = lines.pop()
            for line in lines:
                text = line.decode("ascii", "replace").strip()
                if text.startswith("time,"):
                    return text.split(","), buffer
        _no_header[self.port] = time.time()
        raise IOError(f"no header from {self.port} within {HEADER_TIMEOUT} s")

    def run(self):
        while self.running:
            try:
                chunk = self.serial.read(self.serial.in_waiting or 1)
            except Exception as e:  # E.g. the Teensy was unplugged.
                if self.running:
                    self.error = f"{type(e).__name__}: {e}"
                    self.serial.close()  # Free the port so a later run can open it again.
                return
            if not chunk:
                continue
            host_time = time.time()
            lines = (self.buffer + chunk).split(b"\n")
            self.buffer = lines.pop()
            self.process(lines, host_time)

    def process(self, lines, host_time):
        rows, skipped = [], []
        for line in lines:
            text = line.decode("ascii", "replace").strip()
            fields = text.split(",")
            try:
                if len(fields) != self.n_columns:
                    raise ValueError
                t = int(fields[0])
            except ValueError:
                if text and not text.startswith("time,"):  # Not the header again (it was asked for more than once).
                    skipped.append(text)
                continue
            rows.append((fields, t))
        if not (rows or skipped):
            return
        with self.lock:
            for session in self.sessions:
                session.add_lines(rows, skipped, host_time)
            for fields, t in rows:
                self.add_to_history(fields, t)
            if rows:
                self.last_time, self.last_host = rows[-1][1], host_time

    def add_to_history(self, fields, t):
        """Keep the latest lines for the scopes and average lines in PLOT_BIN ms bins for the other plots."""
        values = _floats(fields)
        self.latest[self.n_latest % SCOPE_LINES] = values
        self.n_latest += 1
        b = t // PLOT_BIN
        if b != self.bin:
            if self.bin_n:
                self.history[self.n_points % len(self.history)] = self.bin_sum / self.bin_n
                self.n_points += 1
            self.bin, self.bin_sum, self.bin_n = b, np.zeros(self.n_columns), 0
        self.bin_sum += values
        self.bin_n += 1

    def recent(self, names):
        """Time relative to now (s) and the named columns of the binned history, oldest first."""
        with self.lock:
            return self._ordered(self.history, self.n_points, names)

    def recent_lines(self, names, seconds):
        """Time relative to now (s) and the named columns of the lines of the last `seconds`, oldest first."""
        with self.lock:
            t, values = self._ordered(self.latest, self.n_latest, names)
        keep = t >= -seconds
        return t[keep], values[keep]

    def _ordered(self, array, n, names):
        """Time relative to now (s) and the named columns of the n rows written so far to a ring
        buffer, oldest first. Call with the lock held."""
        columns = [0] + [self.header.index(name) for name in names]  # Column 0 is the Teensy's time.
        if n <= len(array):
            data = array[:n, columns]
        else:
            i = n % len(array)
            data = np.concatenate((array[i:, columns], array[:i, columns]))
        now = 0 if self.last_time is None else self.last_time + 1000 * (time.time() - self.last_host)
        return (data[:, 0] - now) / 1000, data[:, 1:]

    def add(self, session):
        with self.lock:
            self.sessions.append(session)

    def remove(self, session):
        with self.lock:
            if session in self.sessions:
                self.sessions.remove(session)

    def close(self):
        self.running = False
        self.thread.join(timeout=1)
        self.serial.close()


def _release(reader):
    """Close reader if no session uses it any more. Call with _readers_lock held."""
    if not reader.sessions:
        if _readers.get(reader.port) is reader:
            del _readers[reader.port]
        reader.close()


def _unit_of(column):
    """Unit of a per-unit column (RH2 -> 2), None for a column shared by all units (therm)."""
    match = re.fullmatch(r"\D+(\d+)", column)
    return int(match.group(1)) if match else None


def _floats(fields):
    try:
        return np.array(fields, dtype=float)
    except ValueError:
        return np.array([_float(field) for field in fields])


def _float(text):
    try:
        return float(text)
    except ValueError:
        return np.nan
