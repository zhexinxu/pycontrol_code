"""Run four hygrostats at four RH levels, reshuffling them every 30 minutes."""

from devices.hygrostat import Hygrostat
import pyControl.utility as pc
from hardware_definition import board, teensy_sync


pc.v.session_duration = 1 * pc.hour 
pc.v.default_flowrate = 2000  # mL/min
pc.v.rh_setpoints = [0, 30, 70, 100]
pc.v.swap_intervals = [5, 25, 45]  # minutes

events = ["teensy_sync", "swap", "session_timer"]
states = ["task_on"]
initial_state = "task_on"

# The four hygrostats share the UART and are addressed by their Teensy IDs.
hygrostats = [
    Hygrostat(port=board.port_4, baudrate=115200, ID=device_id)
    for device_id in range(4)
]


def shuffled_setpoints():
    """Return a random permutation of the four configured RH setpoints."""
    assignment = list(pc.v.rh_setpoints)
    for index in range(len(assignment) - 1, 0, -1):
        swap_index = int(pc.random() * (index + 1))
        assignment[index], assignment[swap_index] = (
            assignment[swap_index],
            assignment[index],
        )
    return assignment


def apply_setpoints():
    assignment = shuffled_setpoints()
    for hygrostat, rh in zip(hygrostats, assignment):
        hygrostat.set_humidity(rh)
        hygrostat.set_flowrate(pc.v.default_flowrate)

    pc.v.rh_1, pc.v.rh_2, pc.v.rh_3, pc.v.rh_4 = assignment
    pc.print_variables([
        "rh_1", "rh_2", "rh_3", "rh_4", "rh_setpoints", "swap_intervals"
        ])


def run_start():
    pc.set_timer("session_timer", pc.v.session_duration)
    for interval in pc.v.swap_intervals:
        pc.set_timer("swap", interval * 60 * pc.second)

    for hygrostat in hygrostats:
        hygrostat.begin()


def all_states(event):
    if event == "swap":
        apply_setpoints()
    elif event == "session_timer":
        pc.stop_framework()


def run_end():
    for hygrostat in hygrostats:
        hygrostat.set_humidity(50)
        hygrostat.set_flowrate(pc.v.default_flowrate)
