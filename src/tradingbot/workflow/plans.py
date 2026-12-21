"""Quality score, preliminary trade plans and the portfolio risk check.

Plans are preliminary: reference prices from daily bars of D, one slippage assumption,
whole-share sizing from risk/sizing.py (RISK_MODEL §2) and the portfolio limits of
risk/limits.py (RISK_MODEL §3). No order is created anywhere.

Scoring: ``RuleQualityScorer`` is an [A] transparent rule score 0-100 (components listed
in the output). It only orders candidates for review; it is not a validated edge and no
threshold in it was fitted to outcomes. ``Scorer`` is the hook for a later local model
(e.g. a service on the RTX 5060 Ti fed by labeling.window.pit_window): it receives the
same Setup and must return a score plus components, so it can run in shadow next to the
rule score without changing the workflow.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from tradingbot.risk.limits import LimitParams
from tradingbot.risk.sizing import APPROVED, RiskParams, position_size
from tradingbot.workflow.setups import BREAKOUT, EP, Setup


class Scorer(Protocol):
    name: str

    def score(self, setup: Setup, rs_pct: float | None) -> tuple[float, dict]: ...


def _clip01(x: float) -> float:
    return float(min(1.0, max(0.0, x))) if np.isfinite(x) else 0.0


@dataclass(frozen=True)
class RuleQualityScorer:
    name: str = "rule_quality_v1"

    def score(self, setup: Setup, rs_pct: float | None) -> tuple[float, dict]:
        m = setup.metrics
        comp: dict[str, float] = {"rs": _clip01(rs_pct if rs_pct is not None else 0.0)}
        if setup.setup == BREAKOUT:
            comp["tightness"] = _clip01(1 - m["tightness"] / 0.6)
            comp["shallow"] = _clip01(1 - m["depth"] / 0.25)
            comp["near_high"] = _clip01(1 - m["pct_below_high"] / 0.10)
            comp["above_sma20"] = _clip01(1 - m["closes_below_sma20"] / 4)
            comp["prior_move"] = _clip01((m["prior_move"] - 0.3) / 0.7)
        elif setup.setup == EP:
            comp["gap"] = _clip01((m["gap"] - 0.10) / 0.20)
            comp["volume"] = _clip01((m["rel_volume"] - 3) / 7)
            comp["neglected"] = 1.0 if "neglected_prior" in setup.flags else 0.0
            comp["no_recent_ep"] = 0.0 if "second_ep_recent" in setup.flags else 1.0
            comp["held_gap"] = _clip01(0.5 + m["close_vs_open"] * 10)
        else:
            return float("nan"), comp
        return round(100 * float(np.mean(list(comp.values()))), 1), comp


@dataclass(frozen=True)
class PlanParams:
    equity_usd: float
    slippage: float = 0.002  # [A] on the stop-buy trigger
    adr_stop_mult: float = 1.0  # [D] stop never wider than ADR (EP: <=1x, at most 1.5x)
    risk: RiskParams = field(default_factory=RiskParams)
    limits: LimitParams = field(default_factory=LimitParams)


def plan_for(setup: Setup, p: PlanParams) -> dict:
    """Preliminary entry/stop/size. Non-executable setups get reference levels only."""
    d: dict = {"ticker": setup.ticker, "setup": setup.setup, "side": setup.side}
    if not setup.executable:
        d.update(status="reference_only", entry=setup.entry_ref, stop=setup.stop_ref)
        return d
    entry = setup.entry_ref * (1 + p.slippage)
    cap = entry * (1 - p.adr_stop_mult * setup.adr20) if np.isfinite(setup.adr20) else np.nan
    stop = max(setup.stop_ref, cap) if np.isfinite(cap) else setup.stop_ref
    d.update(
        entry=entry, stop=stop, stop_capped_by_adr=bool(np.isfinite(cap) and cap > setup.stop_ref)
    )
    if not (0 < stop < entry):
        d.update(status="stop_invalid", shares=0)
        return d
    size = position_size(p.equity_usd, entry, stop, p.risk)
    risk_usd = size.shares * (entry - stop)
    d.update(
        stop_pct=1 - stop / entry,
        shares=size.shares,
        position_usd=size.shares * entry,
        risk_usd=risk_usd,
        risk_pct=risk_usd / p.equity_usd,
        capped_by_position_pct=size.capped_by_position_pct,
        status="sized" if size.reason == APPROVED else size.reason,
    )
    return d


def portfolio_check(plans: list[dict], p: PlanParams) -> list[dict]:
    """Walk sized plans by score (highest first) and mark those beyond the open-position or
    open-risk limits. Assumes an empty book (no open positions are known here)."""
    order = sorted(
        (i for i, x in enumerate(plans) if x.get("status") == "sized"),
        key=lambda i: (-np.nan_to_num(plans[i].get("score", 0.0), nan=0.0), plans[i]["ticker"]),
    )
    n, risk = 0, 0.0
    lim = p.limits
    for i in order:
        x = plans[i]
        if lim.max_open_positions is not None and n + 1 > lim.max_open_positions:
            x["portfolio"] = "over_max_positions"
            continue
        if (
            lim.max_open_risk_pct is not None
            and risk + x["risk_pct"] > lim.max_open_risk_pct + 1e-12
        ):
            x["portfolio"] = "over_open_risk"
            continue
        n += 1
        risk += x["risk_pct"]
        x["portfolio"] = "within_limits"
    return plans
