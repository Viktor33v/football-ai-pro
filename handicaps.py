"""Regular-time half-goal handicaps for the home (Ф1) and away (Ф2) sides."""
from math import exp

# The numeric IDs extend the legacy goal journal without changing existing IDs.
HANDICAPS = {
    5: ("Ф1 +1.5", 1, 1.5),
    6: ("Ф1 -1.5", 1, -1.5),
    7: ("Ф2 +1.5", -1, 1.5),
    8: ("Ф2 -1.5", -1, -1.5),
}
HANDICAP_LABELS = {label: (side, line) for label, side, line in HANDICAPS.values()}


def outcomes(home, away):
    return {index: int(side * (home - away) + line > 0)
            for index, (_, side, line) in HANDICAPS.items()}


def probabilities(home_rate, away_rate):
    def poisson(rate):
        masses = [exp(-rate)]
        for score in range(1, 61):
            masses.append(masses[-1] * rate / score)
        normalizer = sum(masses)
        return [mass / normalizer for mass in masses]

    home, away = poisson(home_rate), poisson(away_rate)
    away_cdf = []
    running = 0.0
    for mass in away:
        running += mass
        away_cdf.append(running)
    home_minus = sum(mass * away_cdf[score - 2] for score, mass in enumerate(home) if score >= 2)
    home_plus = sum(mass * away_cdf[min(score + 1, 60)] for score, mass in enumerate(home))
    home_minus = min(1.0, max(0.0, home_minus))
    home_plus = min(1.0, max(0.0, home_plus))
    return {5: home_plus, 6: home_minus, 7: 1 - home_minus, 8: 1 - home_plus}
