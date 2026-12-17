"""Stable protocol identities. Dictionary order may affect scheduling only."""
from types import MappingProxyType

NEMOTRON = "nvidia/nemotron-3-ultra-550b-a55b:free"
FLINT = "recursive/flint-v1.1:free"
GEMMA = "google/gemma-4-31b-it:free"
MODELS = MappingProxyType({NEMOTRON: "Nemotron", FLINT: "Flint", GEMMA: "Gemma 31B"})
# Declared identities for synthetic provenance checks, not verified weights.
ORIGINS = MappingProxyType({NEMOTRON: ("nvidia", "nemotron-3"),
                            FLINT: ("recursive", "flint-v1.1"),
                            GEMMA: ("google", "gemma-4")})
# Offline fixture identifiers only. Never accept a registry from a prediction.
SYNTHETIC_SOURCES = MappingProxyType({
    NEMOTRON: "sim-nvidia", FLINT: "sim-recursive", GEMMA: "sim-google",
})


def exact_model(requested, returned):
    return (type(requested) is str and type(returned) is str and requested in MODELS
            and requested in ORIGINS and requested == returned)


# Frozen only for reading the V0.5 migration. Never derive this from current order.
V5_ORDER = (NEMOTRON, FLINT, GEMMA)
CAPS = MappingProxyType({"research": 12, "football": 8, "tactic": 6, "gol": 6})
DAILY = 32
if sum(CAPS.values()) != DAILY:
    raise RuntimeError("invalid_budget")


def slot_id(model, stage, product="research"):
    if model not in MODELS or product not in CAPS:
        raise ValueError("unknown_id")
    allowed = ("math", "full", "canary") if product == "research" else ("shadow",)
    if stage not in allowed:
        raise ValueError("unknown_stage")
    return "|".join((product, model, stage))


def split_slot(slot):
    product, model, stage = slot.split("|")
    slot_id(model, stage, product)
    return product, model, stage
