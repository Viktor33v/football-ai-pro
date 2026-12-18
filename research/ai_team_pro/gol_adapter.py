"""ГОЛ PRO synthetic half rates. Only the first-half line has an input price."""
from adapter_input import number, read


def adapt(raw):
    fixture, feed, v = read(raw, "gol.snapshot.v1", "first_rate", "second_rate", "first_over05")
    feed["rates"] = dict(first=number(v["first_rate"], 30), second=number(v["second_rate"], 30))
    feed["goals"] = {"p": {"0": number(v["first_over05"])}}
    return fixture, feed
