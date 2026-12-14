from source.gui.api import Api
from source.gui import psychometric_window
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import numpy as np
from datetime import datetime
import psignifit as ps

# online psychometric curve with nested conditions (eg flowrate)
# All animals' curves are in one window, a panel each (see source/gui/psychometric_window.py).
class online_psychometric_curve_nested(Api):
    legend_width = 200  # pixels beside the panel's axes, for the legend

    def __init__(self):
        super().__init__()

        # Names of task variables coming from the board
        self.x_var      = 'current_RH'      # stimulus value / RH
        self.choice_var = 'choice'          # "left" / "right" / None
        self.err_var    = 'early_err_flag'  # flag for early/invalid trials
        self.trial_var  = 'n_total_trials'  # trial number, so no trial is counted twice
        self.cond_var   = ''                # nested conditions
        self.moist_side = 'left'            # correct side for moist

        # Per-condition online psychometric data:
        # cond_value -> dict(x_vals=[...], x_cnts=[...], n_trials=[...])
        self.cond_data = {}

        self.subject_ID = None
        self.file_path = None
        self.acc = 0
        self.last_trial = None  # trial number of the last trial seen
        self.fits = []          # (cond_val, color, fit result, PSE, JND) once the run has stopped
        self.reported = set()   # errors already shown in the log

        psychometric_window.new_api(self)

    def _report(self, where, error):
        """An error here must not stop the run. print() goes to the console, which is usually
        not visible, so also show each error once in the pyControl log."""
        msg = f'Online psychometric curve: error in {where}: {error!r}'
        print(msg)
        if msg not in self.reported:
            self.reported.add(msg)
            try:
                self.print_to_log('\n' + msg)
            except Exception:
                pass

    def _style_axes(self, ax):
        """Black background, white ticks / labels / spines (clearing the axes resets them)."""
        ax.set_facecolor('black')

        ax.tick_params(colors='white')
        for spine in ax.spines.values():
            spine.set_color('white')

        ax.xaxis.label.set_color('white')
        ax.yaxis.label.set_color('white')
        ax.title.set_color('white')

        ax.set_xlabel(self.x_var)
        ax.set_ylabel('P(moist choice)')
        ax.set_ylim(-0.05, 1.05)

    def _conditions(self):
        """(condition value, color) in ascending order of the condition, blue to red."""
        cond_values = sorted(
            self.cond_data.keys(),
            key=lambda c: (0, c, '') if isinstance(c, (int, float)) else (1, 0, str(c))
        )
        colors = plt.cm.coolwarm(np.linspace(0, 0.8, len(cond_values)))
        return list(zip(cond_values, colors))

    def _label(self, cond_val):
        return f'{cond_val:g}' if isinstance(cond_val, (int, float)) else str(cond_val)

    def _legend(self, ax, handles):
        """Legend to the right of the axes, so it never covers the data."""
        if len(handles) == 0:
            return
        leg = ax.legend(
            handles=handles, title=self.cond_var if self.cond_var else None,
            loc='upper left', bbox_to_anchor=(1.02, 1.0), borderaxespad=0,
            frameon=False, fontsize=8
        )
        for text in leg.get_texts():
            text.set_color('white')
        leg.get_title().set_color('white')

    # runs at the start of session
    def run_start(self):
        try:
            # Reset per-condition data and accuracy
            self.cond_data = {}
            self.cond_var = ''
            self.acc = 0
            self.last_trial = None
            self.fits = []

            self.subject_ID = self.board.data_logger.subject_ID

            # update moist side based on subject ID
            if self.subject_ID and (len(self.subject_ID) > 0):
                try:
                    self.moist_side = 'left' if int(self.subject_ID.split("_")[0][-1]) % 2 == 1 else 'right'
                except Exception:
                    pass
                print(f'moist side {self.moist_side}')

            if self.board.data_logger.file_path is not None:
                self.file_path = self.board.data_logger.file_path.replace('.tsv', '_psychometric.pdf')

            self.title_str = (self.subject_ID if self.subject_ID is not None else '') + \
                                datetime.now().strftime(' %Y-%m-%d')

            # a panel in the window shared by all animals, which calls draw_panel() to fill it
            psychometric_window.start(self, legend_width=self.legend_width)

        except Exception as e:
            self._report('run_start()', e)

    def _update_internal_counts(self, x_val, moist_choice, cond_val):
        """
        Update running counts for a single completed, valid trial.

        x_val        : stimulus value
        moist_choice : boolean, True if trial was a "moist" choice
        cond_val     : value of condition variable (e.g. flowrate)
        """
        try:
            # Initialize container for this condition if needed
            if cond_val not in self.cond_data:
                self.cond_data[cond_val] = {
                    'x_vals': [],
                    'x_cnts': [],
                    'n_trials': []
                }

            cd = self.cond_data[cond_val]

            if x_val in cd['x_vals']:
                idx = cd['x_vals'].index(x_val)
                cd['n_trials'][idx] += 1
                if moist_choice:
                    cd['x_cnts'][idx] += 1
            else:
                cd['x_vals'].append(x_val)
                cd['n_trials'].append(1)
                cd['x_cnts'].append(1 if moist_choice else 0)

                # keep x_vals sorted (and keep counts aligned)
                order = np.argsort(cd['x_vals'])
                cd['x_vals']   = list(np.array(cd['x_vals'])[order])
                cd['n_trials'] = list(np.array(cd['n_trials'])[order])
                cd['x_cnts']   = list(np.array(cd['x_cnts'])[order])
        except Exception as e:
            self._report('_update_internal_counts()', e)

    def draw_panel(self, ax):
        """
        Draw the curves on ax, one per unique cond_var value: the fits once the run has
        stopped, before that the proportions and their error bars.
        Called by psychometric_window: for this animal's panel after each changed(),
        and for the PDF.
        """
        ax.clear()
        handles = []
        total_n = sum(sum(cd['n_trials']) for cd in self.cond_data.values())
        acc = self.acc if self.acc is not None else 0.0
        title = self.title_str

        if len(self.fits) > 0:
            for cond_val, color, res, PSE, JND in self.fits:
                psychometric_window.plot_fit(  # psignifit's plot_psychometric_function
                    res,
                    line_color=color,
                    data_color=color,
                    ax=ax,
                    estimate_type='mean',
                    plot_parameter=False
                )
                handles.append(Line2D(
                    [], [], color=color, marker='o', lw=2,
                    label=f'{self._label(cond_val)}  (PSE {PSE:1.1f}, JND {JND:1.1f})'
                ))
            title = f'{self.title_str} \n(N = {int(total_n)}, accuracy {acc:1.2f})'

        elif total_n > 0:
            for cond_val, color in self._conditions():
                cd = self.cond_data[cond_val]
                if len(cd['x_vals']) == 0:
                    continue

                x = np.array(cd['x_vals'], dtype=float)
                n = np.array(cd['n_trials'], dtype=float)
                k_moist = np.array(cd['x_cnts'], dtype=float)

                p_moist = k_moist / n
                se = np.sqrt(p_moist * (1.0 - p_moist) / n)

                handles.append(ax.errorbar(
                    x, p_moist, yerr=se,
                    fmt='-o',
                    color=color,
                    ecolor=color,
                    capsize=0,
                    label=f'{self._label(cond_val)}  (N = {int(n.sum())})'
                ))
            title = f'{self.title_str} (N = {int(total_n)}, accuracy {acc:1.3f})'

        self._style_axes(ax)  # after plotting: psignifit sets its own axis labels
        ax.set_title(title)
        self._legend(ax, handles)

    # this is called repeatedly during the session
    def process_data_user(self, data):
        """
        data['vars'] is a list of named tuples with fields .name and .value.

        We wait until we see a set of variables that includes:
            - current_RH          (stimulus)
            - choice              ("left"/"right"/None)
            - early_err_flag == 0 (valid trial)
        Then we treat that as one completed trial and update the psychometric.
        """
        try:
            if len(data['vars']) == 0:
                return

            # make simple dicts: name -> value, one per message from the board.
            # data['vars'] holds the variables of every message since the last call in one list
            # (a repeated name starts the next message), so trials arriving together stay separate.
            messages = [{}]
            for v in data['vars']:
                if v.name in messages[-1]:
                    messages.append({})
                messages[-1][v.name] = v.value

            for vars_dict in messages:
                self._process_trial(vars_dict)

        except Exception as e:
            self._report('process_data_user()', e)

    def _process_trial(self, vars_dict):
        """Count the trial in one message's variables, if it is a completed, valid trial."""
        # ensure we have all needed variables
        if (self.x_var not in vars_dict or
                self.choice_var not in vars_dict or
                self.err_var not in vars_dict):
            return

        # The board also sends all its variables when the run starts and when it stops.
        # Those repeat the last trial's number (with early_err_flag reset and the next trial's
        # stimulus), so use each trial number once.
        if self.trial_var in vars_dict:
            if vars_dict[self.trial_var] == self.last_trial:
                return
            self.last_trial = vars_dict[self.trial_var]

        x_val  = vars_dict[self.x_var]
        err    = vars_dict[self.err_var]
        choice = vars_dict[self.choice_var]
        self.acc = vars_dict['overall_ave_correct'] if 'overall_ave_correct' in vars_dict else None
        psychometric_window.changed(self)  # the window redraws this animal's panel

        # get condition value (e.g. flowrate); if missing, use a default label
        if self.cond_var == '' and vars_dict.get('nested_var'):
            self.cond_var = vars_dict['nested_var']

        cond_val = vars_dict.get(self.cond_var, 'cond_default')

        # skip invalid / early-error trials
        if bool(err):
            return

        # make sure choice is defined
        if choice is None:
            return

        # Expecting string "left" or "right"
        if choice not in ("left", "right"):
            return

        moist_choice = (choice == self.moist_side)

        # Update internal counts (per condition)
        self._update_internal_counts(x_val, moist_choice, cond_val)

    def run_stop(self):
        # Fit and save separate psychometric functions per condition
        try:
            if self.subject_ID is not None and self.file_path is not None:
                fits = []

                for cond_val, color in self._conditions():
                    cd = self.cond_data[cond_val]
                    if sum(cd['n_trials']) <= 5:
                        continue  # not enough data to fit

                    # prepare data for psignifit: columns (x, k, n)
                    data = np.column_stack((
                        np.array(cd['x_vals'], dtype=float),
                        np.array(cd['x_cnts'], dtype=float),
                        np.array(cd['n_trials'], dtype=float)
                    ))

                    # fitting
                    try:
                        res = ps.psignifit(data, experiment_type='yes/no',
                                           sigmoid='gauss', debug=True, stimulus_range=[0,100])

                        # params
                        PSE = res.threshold(0.5, unscaled=True)[0]
                        JND = (res.threshold(0.75, unscaled=True)[0]
                               - res.threshold(0.25, unscaled=True)[0]) / 2
                    except Exception as e:
                        self._report(f'the fit for {self.cond_var}={cond_val}', e)
                        continue

                    print(
                        f"[{self.cond_var}={cond_val}] "
                        f"PSE: {PSE: 1.3f}, JND: {JND: 1.3f}, "
                        f"lapses: {res.parameter_estimate['gamma']:1.3f}, "
                        f"{res.parameter_estimate['lambda']:1.3f}, "
                        f"eta: {res.parameter_estimate['eta']:1.3e}"
                    )

                    # dump results in a npz file, per condition
                    base_npz_path = self.file_path.replace('.pdf', f'_{self.cond_var}-{cond_val}.npz')
                    np.savez(
                        base_npz_path,
                        data=data,
                        parameter_estimate=res.parameter_estimate,
                        parameter_confidence_intervals=res.confidence_intervals,
                        PSE=PSE,
                        JND=JND,
                        cond_var=self.cond_var,
                        cond_val=cond_val
                    )

                    fits.append((cond_val, color, res, PSE, JND))

                # all fitted psychometrics in the panel (the online plot stays if nothing was fitted)
                self.fits = fits
                psychometric_window.changed(self)

                # save PDF: this animal's curves as a figure of their own
                psychometric_window.save(self, self.file_path, right=0.68)  # room for the legend

        except Exception as e:
            self._report('run_stop()', e)
