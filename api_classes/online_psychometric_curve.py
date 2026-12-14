import random
from source.gui.api import Api
from source.gui import psychometric_window
import numpy as np
from datetime import datetime
import psignifit as ps

# All animals' curves are in one window, a panel each (see source/gui/psychometric_window.py).
class online_psychometric_curve(Api):
    def __init__(self):
        super().__init__()

        # Names of task variables coming from the board
        self.x_var      = 'current_RH'      # stimulus value / RH
        self.choice_var = 'choice'          # "left" / "right" / None
        self.err_var    = 'early_err_flag'  # flag for early/invalid trials
        self.moist_side = 'left'            # correct side for moist

        # Containers for online psychometric data
        self.x_vals    = []  # unique stimulus values
        self.x_cnts = []  # number of "moist" choices at each stimulus
        self.n_trials  = []  # total valid trials at each stimulus

        self.subject_ID = None
        self.file_path = None
        self.acc = 0
        self.fit = None  # (fit result, PSE, JND) once the run has stopped

        psychometric_window.new_api(self)

    # runs at the start of session
    def run_start(self):
        self.x_vals = []
        self.x_cnts = []
        self.n_trials  = []
        self.acc = 0
        self.fit = None

        self.subject_ID = self.board.data_logger.subject_ID

        # update moist side based on subject ID
        if self.subject_ID and len(self.subject_ID) > 0:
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
        psychometric_window.start(self)

    def _update_internal_counts(self, x_val, moist_choice):
        """
        Update the running counts for a single completed, valid trial.
        x_val       : stimulus value
        moist_choice : boolean, True if trial was a "moist" choice
        """
        if x_val in self.x_vals:
            idx = self.x_vals.index(x_val)
            self.n_trials[idx] += 1
            if moist_choice:
                self.x_cnts[idx] += 1
        else:
            # new stimulus level
            self.x_vals.append(x_val)
            self.n_trials.append(1)
            self.x_cnts.append(1 if moist_choice else 0)

            # keep x_vals sorted (and keep counts aligned)
            order = np.argsort(self.x_vals)
            self.x_vals    = list(np.array(self.x_vals)[order])
            self.n_trials  = list(np.array(self.n_trials)[order])
            self.x_cnts = list(np.array(self.x_cnts)[order])

    def draw_panel(self, ax):
        """
        Draw the curve on ax: the fit once the run has stopped, before that the
        proportions and their error bars.
        Called by psychometric_window: for this animal's panel after each changed(),
        and for the PDF.
        """
        ax.clear()

        # Black background, white ticks / labels / spines (clearing resets them)
        ax.set_facecolor('black')

        ax.tick_params(colors='white')
        for spine in ax.spines.values():
            spine.set_color('white')

        ax.xaxis.label.set_color('white')
        ax.yaxis.label.set_color('white')
        ax.title.set_color('white')

        acc = self.acc if self.acc is not None else 0.0
        title = self.title_str

        if self.fit is not None:
            res, PSE, JND = self.fit
            # psignifit's plot_psychometric_function
            psychometric_window.plot_fit(res, line_color='w', data_color='C0', ax=ax, estimate_type='mean')
            title = f'{self.title_str} \n(N = {sum(self.n_trials):g}, accuracy {acc:1.2f}, JND {JND:1.1f}, PSE {PSE:1.1f})'

        elif len(self.x_vals) > 0:
            x = np.array(self.x_vals, dtype=float)
            n = np.array(self.n_trials, dtype=float)
            k_left = np.array(self.x_cnts, dtype=float)

            p_left = k_left / n  # proportion of left choices

            # binomial standard error
            se = np.sqrt(p_left * (1.0 - p_left) / n)

            # Connect dots: line + markers
            ax.errorbar(
                x, p_left, yerr=se,
                fmt='-o',          # line + circle markers
                color='C0',     # line + marker color
                ecolor='C0',    # error bar color
                capsize=0
            )
            title = f'{self.title_str} (N = {int(n.sum())}, accuracy {acc:1.3f})'

        ax.set_xlabel(self.x_var)
        ax.set_ylabel('P(moist choice)')
        ax.set_ylim(-0.05, 1.05)
        ax.set_title(title)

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

            # make a simple dict: name -> value
            vars_dict = {v.name: v.value for v in data['vars']}

            # ensure we have all needed variables
            if (self.x_var not in vars_dict or
                    self.choice_var not in vars_dict or
                    self.err_var not in vars_dict):
                return

            x_val  = vars_dict[self.x_var]
            err    = vars_dict[self.err_var]
            choice = vars_dict[self.choice_var]
            self.acc = vars_dict['overall_ave_correct'] if 'overall_ave_correct' in vars_dict else None
            psychometric_window.changed(self)  # the window redraws this animal's panel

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

            # Update internal counts and redraw psychometric
            self._update_internal_counts(x_val, moist_choice)

        except Exception as e:
            print("Error in process_data_user():", repr(e))

    def run_stop(self):
        # Fit the psychometric function, show it in the panel and save it
        try:
            if self.subject_ID is not None:
                # fit psychometric function
                if sum(self.n_trials) > 5:
                    # fitting
                    data = np.column_stack((self.x_vals, self.x_cnts, self.n_trials))
                    res = ps.psignifit(data, experiment_type='yes/no', sigmoid='gauss', debug=False, stimulus_range=[0,100])

                    # params
                    PSE = res.threshold(0.5, unscaled=True)[0]
                    JND = (res.threshold(0.75, unscaled=True)[0] - res.threshold(0.25, unscaled=True)[0]) / 2

                    print(f"PSE: {PSE: 1.3f}, JND: {JND: 1.3f}, lapses: {res.parameter_estimate['gamma']:1.3f}, {res.parameter_estimate['lambda']:1.3f}, eta: {res.parameter_estimate['eta']:1.3e}")

                    # dump results in a npz file
                    if self.subject_ID is not None:
                        np.savez(self.file_path.replace('.pdf', '.npz'),
                                data=data,
                                parameter_estimate=res.parameter_estimate,
                                parameter_confidence_intervals=res.confidence_intervals,
                                PSE=PSE,
                                JND=JND)

                    # the fit replaces the online curve in the panel
                    self.fit = (res, PSE, JND)
                    psychometric_window.changed(self)

                # save PDF: this animal's curve as a figure of its own
                psychometric_window.save(self, self.file_path, figsize=(6.4, 4.8))

        except Exception as e:
            print("Error in online_psychometric_curve.run_stop():", repr(e))

