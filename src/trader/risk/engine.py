"""Run every rule that applies to a proposal. All of them must pass."""

from dataclasses import dataclass, field

from trader.models import Action, Proposal
from trader.risk import rules
from trader.risk.context import Context
from trader.risk.structure import Structure


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    failures: dict[str, str] = field(default_factory=dict)  # rule name -> reason
    structure: Structure | None = None  # for trades being opened

    @property
    def reason(self) -> str:
        return "; ".join(f"{name}: {why}" for name, why in self.failures.items())


def evaluate(p: Proposal, c: Context) -> Verdict:
    if p.action is Action.OPEN:
        chosen = rules.ENTRY_RULES
    elif p.action is Action.CLOSE:
        chosen = rules.CLOSE_RULES
    else:
        why = f"{p.action} isn't built; close the trade, then open a new one"
        return Verdict(False, {"action_supported": why})
    failures: dict[str, str] = {}
    for rule in chosen:
        try:
            why = rule(p, c)
        except Exception as e:  # a rule that breaks never lets a trade through
            why = f"couldn't be checked ({type(e).__name__})"
        if why is not None:
            failures[rule.__name__] = why
    structure = rules.structure_of(p) if p.action is Action.OPEN else None
    # An empty rule list would otherwise allow everything.
    return Verdict(bool(chosen) and not failures, failures, structure)
