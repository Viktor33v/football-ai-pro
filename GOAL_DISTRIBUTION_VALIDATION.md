# Goal distribution validation protocol

Research only; no production activation or threshold changes.

For each half independently estimate P(0), P(1), P(2+), enforce nonnegative probabilities summing to one, and derive P(1+)=1-P(0). Never multiply half probabilities without a validated dependence model. For full-match totals and BTTS use a coherent joint home/away score distribution, not independent half marginal shortcuts.

Compare existing model against league baseline and candidate models on chronological walk-forward splits, with all features available before kickoff. Audit zero-goal frequency, Brier score for 0, 1+, 2+, multiclass log loss, reliability bins (including 55–65% for 2+), sample sizes and uncertainty. Compare home/away and recent 5/10/20 match features with shrinkage; lineup features only when timestamped and available. Separate first and second half; do not use actual first-half results for pre-match forecasts. Report missing data and avoid selecting thresholds on final holdout. Minimum 30 observations per market is a reporting floor, not proof of quality. Preserve frozen forward journals and existing production settings; no paid APIs. Require independent forward validation and compatibility tests before activation.

Display P(0), P(1), P(2+) and P(1+) as research probabilities, not guarantees. Do not infer joint four-goal probability from two separate half estimates.
