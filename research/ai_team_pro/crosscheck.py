"""Two independent checks of the V0.2 score matrix, stdlib only."""
import math
from decimal import Decimal as D, localcontext


def conditional():
    # Total goals ~ Poisson. Conditional on total, home goals ~ Binomial.
    with localcontext() as ctx:
        ctx.prec = 55
        h, a = D("1.6"), D("1.1")
        base = (-(h+a)).exp()
        shift = base*h*a*D(".05")
        total = base
        win = draw = one = both = high = D(0)
        for n in range(65):
            for i in range(n+1):
                p = total*math.comb(n, i)*(h/(h+a))**i*(a/(h+a))**(n-i)
                diff = 2*i-n
                win += p*(diff > 0)
                draw += p*(diff == 0)
                one += p*(diff == 1)
                both += p*(0 < i < n)
                high += p*(n >= 3)
            total *= (h+a)/(n+1)
        win -= shift
        draw += 2*shift
        one -= shift
        loss = 1-win-draw

        def tail(rate, start):
            r = D(rate)
            return (-r).exp()*sum(r**n/math.factorial(n) for n in range(start, 90))

        return dict(poisson_00=base, dc_00=base+shift, home=win, draw=draw,
                    away=loss, btts=both+shift, home_minus1_win=win-one,
                    home_minus1_push=one, home_minus1_loss=1-win, away_plus05=1-win,
                    over25=high, under25=1-high, over2_push=base*(h+a)**2/2+shift,
                    first_over05=tail("1.15",1), second_over05=tail("1.55",1),
                    corners_over95=tail("9.5",10), cards_over35=tail("3.2",4),
                    dnb_push=draw, dnb_fair=1+loss/win, dnb_ev=win*D("1.8")+draw-1)


def difference():
    # Skellam series by recurrence for a goal gap k, then analytic DC shifts.
    h, a = 1.6, 1.1
    base = math.exp(-2.7)
    delta = base*.088

    def gap(k):
        n = abs(k)
        term = base*(h if k > 0 else a)**n/math.factorial(n)
        terms = [term]
        for i in range(1, 40):
            term *= h*a/(i*(i+n))
            terms.append(term)
        return math.fsum(terms)

    def lower(rate, k):
        term = math.exp(-rate)
        acc = term
        for j in range(1, k+1):
            term *= rate/j
            acc += term
        return acc

    home = math.fsum(gap(k) for k in range(1, 40))-delta
    away = math.fsum(gap(-k) for k in range(1, 40))-delta
    draw = gap(0)+2*delta
    return dict(poisson_00=base, dc_00=base*1.088, home=home, draw=draw, away=away,
                btts=math.expm1(-h)*math.expm1(-a)+delta,
                home_minus1_win=math.fsum(gap(k) for k in range(2, 40)),
                home_minus1_push=gap(1)-delta, home_minus1_loss=away+draw,
                away_plus05=away+draw, over25=1-lower(2.7,2), under25=lower(2.7,2),
                over2_push=lower(2.7,2)-lower(2.7,1)+delta,
                first_over05=-math.expm1(-1.15), second_over05=-math.expm1(-1.55),
                corners_over95=1-lower(9.5,9), cards_over35=1-lower(3.2,3),
                dnb_push=draw, dnb_fair=(home+away)/home, dnb_ev=.8*home-away)


if __name__ == "__main__":
    from benchmark import reference
    baseline = reference()
    for fn in (conditional, difference):
        values = fn()
        if values.keys() != baseline.keys() or len(values) != 20:
            raise ValueError("coverage")
        print(fn.__name__, max(abs(float(values[k])-v) for k, v in baseline.items()))
