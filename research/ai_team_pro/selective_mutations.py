"""Assertion-only local mutations, sharing the V4 isolated copy runner."""
from infra_mutations import run

STATS = "test_selective.Statistics."
DATA = "test_selective.Cohort."
BETS = "test_selective.Markets."
CASES = (
    ("wrong-cutoff", "selective_data", "row.cutoff) < row.created",
     "row.cutoff) <= row.created", DATA+"test_late"),
    ("outer-date", "selective_data", "timestamp(label.available) < boundary",
     "timestamp(label.available) <= boundary", DATA+"test_future_labels"),
    ("duplicate", "selective_data", "key not in fixtures and row.case not in games", "True", DATA+"test_window"),
    ("alias", "selective_data", "row.sources == SOURCES", "True", DATA+"test_clone"),
    ("replay", "selective_data", "identifier(rid) not in claims", "True", DATA+"test_replay_id"),
    ("handicap", "selective_data", "diff >= -1", "diff >= 0", BETS+"test_handicap_boundaries"),
    ("second", "selective_data", "second > 1", "second >= 1",
     "test_selective_replay.SecondHalf.test_one_goal"),
    ("brier", "selective_stats", "(self.p[1] - self.y)**2",
     "abs(self.p[1] - self.y)", STATS+"test_binary"),
    ("log", "selective_stats", "-math.log(max(", "-math.log10(max(", STATS+"test_multiclass"),
    ("ece", "selective_stats", "math.fsum(abs(math.fsum(b)) for b in bins)",
     "abs(math.fsum(math.fsum(b) for b in bins))", STATS+"test_binned_ece"),
    ("ties", "selective_stats", 'r["risk"]*r["weight"]',
     'r["risk"]/len(curve)', STATS+"test_tied_aurc"),
    ("risk", "selective_stats", "risk=errors/count", "risk=1-errors/count", STATS+"test_nonmonotone"),
    ("clusters", "selective_stats", "sum(counts)**2 / sum(c*c for c in counts)",
     "sum(counts)", STATS+"test_blocks_not_rows"),
    ("multiplicity", "selective_stats", "radius(eff, GATE_FAMILY, tails=1)",
     "radius(eff, 1, tails=1)", STATS+"test_bonferroni"),
    ("paired", "selective_stats", "a.brier - b.brier", "b.brier - a.brier", STATS+"test_pair_order"),
    ("sparse", "selective_stats", "n < .975*N_BOOT", "n == 0", STATS+"test_small_sample"),
    ("block-ratio", "selective_stats", "estimates.append(num/den)",
     "estimates.append(num/len(ix))", STATS+"test_ratio_of_totals"),
)

if __name__ == "__main__":
    run(CASES)
