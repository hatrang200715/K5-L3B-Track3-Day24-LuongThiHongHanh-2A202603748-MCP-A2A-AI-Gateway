"""L3A multi-agent workflow: coordinator + specialist agents + verifier.

Agents and their scope (see ARCHITECTURE.md):

- ``order-agent``      get_order, get_order_items
- ``payment-agent``    get_payments
- ``shipment-agent``   get_shipment
- ``refund-agent``     get_refunds
- ``policy-agent``     get_policy(topic)
- ``verifier``         no tool calls, cross-checks the draft before it is finalized

Every agent fetches data only through the ResilientGateway; a tool that stays
unreachable after retries degrades the case to ``insufficient_evidence`` /
``needs_investigation`` instead of producing a guessed answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .resilience import ResilientGateway, ToolOutcome
from .trace import TraceWriter

AMOUNT_TOLERANCE_BRL = 0.01

CONFIDENT = 0.9
CONFIDENT_POLICY = 0.85
DEGRADED = 0.4
UNRESOLVED = 0.25


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def _round2(value: float) -> float:
    return round(value + 1e-9, 2)


@dataclass
class CaseContext:
    """Shared per-case state: trace helpers plus every evidence collected."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    case_id: str = ""
    order_id: str | None = None
    refs: list[str] = field(default_factory=list)

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(
            case_id=self.case_id, event_type="task_assigned", actor="coordinator",
            target=agent, decision_code=code,
        )

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(
            case_id=self.case_id, event_type="handoff", actor=agent,
            target="coordinator", decision_code=code,
        )

    def consumed(self, agent: str, tool: str, evidence: dict[str, Any]) -> None:
        ref = evidence.get("evidence_ref")
        if ref:
            self.refs.append(ref)
        self.trace.emit(
            case_id=self.case_id, event_type="tool_result_consumed", actor=agent,
            tool_name=tool, evidence_refs=[ref] if ref else None,
        )

    async def fetch(self, agent: str, tool: str, code: str, **args: str) -> ToolOutcome:
        """Call one tool as ``agent``; degrade instead of raising on gateway failure."""
        self.assign(agent, code)
        outcome = await self.gateway.try_call(tool, case_id=self.case_id, **args)
        if outcome.ok and outcome.evidence is not None:
            self.consumed(agent, tool, outcome.evidence)
        return outcome


@dataclass
class Draft:
    """Working conclusion assembled by the coordinator before verification."""

    primary_issue: str = "insufficient_evidence"
    case_status: str = "needs_investigation"
    confidence: float = UNRESOLVED
    cause_code: str = "EVIDENCE_UNAVAILABLE"
    parties: list[dict[str, Any]] = field(default_factory=list)
    refund: float = 0.0
    refund_lines: list[dict[str, Any]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    claim_verdict: str = "insufficient_evidence"
    claim_confidence: float = 0.5
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    entities: dict[str, list[str]] = field(
        default_factory=lambda: {
            "order_ids": [], "item_ids": [], "seller_ids": [],
            "payment_references": [], "shipment_ids": [],
        }
    )
    downgrade_reason: str | None = None


def _party(party_type: str, party_id: str | None = None) -> dict[str, Any]:
    return {"party_type": party_type, "party_id": party_id}


def _insufficient(ctx: CaseContext, draft: Draft, reason: str, cite: bool = True) -> dict[str, Any]:
    draft.primary_issue = "insufficient_evidence"
    draft.case_status = "needs_investigation"
    draft.confidence = UNRESOLVED
    draft.cause_code = reason
    draft.claim_verdict = "insufficient_evidence"
    draft.parties = [_party("unknown")]
    if cite and ctx.order_id:
        draft.entities["order_ids"] = [ctx.order_id]
    return _finalize(ctx, draft)


def _finalize(ctx: CaseContext, draft: Draft) -> dict[str, Any]:
    """Verifier: cross-check the draft, downgrade it when a check fails."""
    ctx.assign("verifier", "VERIFY_DRAFT")
    issues: list[str] = []
    refund_sum = _round2(sum(line["amount_brl"] for line in draft.refund_lines))
    if refund_sum != _round2(draft.refund):
        issues.append("REFUND_SUM_MISMATCH")
    if draft.case_status == "no_action" and draft.refund != 0.0:
        issues.append("NO_ACTION_WITH_REFUND")
    if draft.primary_issue == "insufficient_evidence" and draft.refund != 0.0:
        issues.append("INSUFFICIENT_WITH_REFUND")
    if not 0.0 <= draft.confidence <= 1.0:
        issues.append("CONFIDENCE_OUT_OF_RANGE")
    if draft.primary_issue == "insufficient_evidence" and draft.confidence > 0.5:
        issues.append("INSUFFICIENT_OVERCONFIDENT")
    if draft.primary_issue != "insufficient_evidence" and not ctx.refs:
        issues.append("CONCLUSION_WITHOUT_EVIDENCE")

    if issues:
        draft.primary_issue = "insufficient_evidence"
        draft.case_status = "needs_investigation"
        draft.confidence = UNRESOLVED
        draft.refund = 0.0
        draft.refund_lines = []
        draft.actions = []
        draft.claim_verdict = "insufficient_evidence"
        draft.cause_code = "VERIFIER_DOWNGRADE"
        draft.parties = [_party("unknown")]
        decision = "DOWNGRADE_" + "_".join(issues)
    else:
        decision = "PASS"

    ctx.trace.emit(
        case_id=ctx.case_id, event_type="verification_completed", actor="verifier",
        decision_code=decision, evidence_refs=ctx.refs[:20] or None,
    )
    ctx.handoff("verifier", decision)

    return {
        "schema_version": "day24-l3a-output-v2",
        "case_id": ctx.case_id,
        "assessment": {
            "primary_issue": draft.primary_issue,
            "case_status": draft.case_status,
            "confidence": draft.confidence,
        },
        "affected_entities": draft.entities,
        "claim_assessments": [{
            "claim_id": "CUSTOMER_CLAIM",
            "verdict": draft.claim_verdict,
            "confidence": draft.claim_confidence,
            "evidence_refs": ctx.refs[:30],
        }],
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": draft.cause_code, "rank": 1}],
            "responsible_parties": draft.parties,
        },
        "evidence_refs": ctx.refs[:30],
        "data_conflicts": draft.conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _round2(draft.refund),
            "refund_lines": draft.refund_lines,
        },
        "resolution_actions": draft.actions,
    }


async def _order_agent(ctx: CaseContext) -> tuple[ToolOutcome | None, ToolOutcome | None]:
    order = await ctx.fetch("order-agent", "get_order", "LOOKUP_ORDER",
                            order_id=ctx.order_id or "")
    items: ToolOutcome | None = None
    if order.ok and order.evidence and order.evidence["data"].get("found", True):
        ctx.handoff("order-agent", "ORDER_FOUND")
        items = await ctx.fetch("order-agent", "get_order_items", "FETCH_ITEMS",
                                order_id=ctx.order_id or "")
        ctx.handoff("order-agent", "ITEMS_FETCHED")
    else:
        ctx.handoff("order-agent", "ORDER_NOT_FOUND" if order.ok else "GATEWAY_UNAVAILABLE")
    return order, items


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case=case, gateway=gateway, trace=trace,
                      case_id=case["case_id"],
                      order_id=(case.get("referenced_order_ids") or [None])[0])
    draft = Draft()

    # --- order agent: does the order exist? ---------------------------------
    order_out, items_out = await _order_agent(ctx)
    if not order_out.ok or order_out.evidence is None:
        return _insufficient(ctx, draft, "ORDER_EVIDENCE_UNAVAILABLE", cite=False)
    order = order_out.evidence["data"]
    if not order.get("found", True):
        # evidence of absence: cite it and conclude there is nothing to investigate
        draft.entities["order_ids"] = [ctx.order_id] if ctx.order_id else []
        return _insufficient(ctx, draft, "ORDER_NOT_FOUND")

    draft.entities["order_ids"] = [order["order_id"]]
    status = order.get("order_status")

    items = items_out.evidence["data"] if (items_out and items_out.ok and items_out.evidence) else None
    item_list = (items or {}).get("items") or []
    items_total = _round2(sum(i["price"] + i["freight_value"] for i in item_list))
    freight_total = _round2(sum(i["freight_value"] for i in item_list))
    draft.entities["item_ids"] = [i["item_id"] for i in item_list]
    draft.entities["seller_ids"] = sorted({i["seller_id"] for i in item_list if i.get("seller_id")})

    # --- payment agent -------------------------------------------------------
    pay_out = await ctx.fetch("payment-agent", "get_payments", "CHECK_PAYMENTS",
                              order_id=order["order_id"])
    ctx.handoff("payment-agent", "PAYMENTS_OK" if pay_out.ok else "GATEWAY_UNAVAILABLE")
    payments = pay_out.evidence["data"].get("payments") if (pay_out.ok and pay_out.evidence) else None
    if payments:
        draft.entities["payment_references"] = [p["payment_reference"] for p in payments]
    captured_total = _round2(sum(p["payment_value"] for p in payments)) if payments else 0.0

    # --- shipment agent ------------------------------------------------------
    ship_out = await ctx.fetch("shipment-agent", "get_shipment", "CHECK_SHIPMENT",
                               order_id=order["order_id"])
    ctx.handoff("shipment-agent", "SHIPMENT_OK" if ship_out.ok else "GATEWAY_UNAVAILABLE")
    shipment = (ship_out.evidence["data"]
                if (ship_out.ok and ship_out.evidence and ship_out.evidence["data"].get("found", True))
                else None)
    if shipment:
        draft.entities["shipment_ids"] = [shipment["shipment_id"]]

    # --- refund agent --------------------------------------------------------
    refund_out = await ctx.fetch("refund-agent", "get_refunds", "CHECK_REFUNDS",
                                 order_id=order["order_id"])
    ctx.handoff("refund-agent", "REFUNDS_OK" if refund_out.ok else "GATEWAY_UNAVAILABLE")
    refunds = refund_out.evidence["data"].get("refunds") if (refund_out.ok and refund_out.evidence) else None
    if refunds is not None:
        refunds = sorted(refunds, key=lambda r: r.get("requested_at") or "")

    # --- source conflicts: carrier tracking is authoritative -----------------
    delivery_ts: datetime | None = None
    order_delivered = _ts(order.get("order_delivered_customer_date"))
    if shipment and shipment.get("delivered_at"):
        delivery_ts = _ts(shipment["delivered_at"])
        if order_delivered and delivery_ts and delivery_ts != order_delivered:
            draft.conflicts.append({
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
            })
    elif order_delivered:
        delivery_ts = order_delivered

    # --- policy agent --------------------------------------------------------
    topics: list[str] = []
    if refunds:
        topics.append("refund_sla")
    elif status in ("canceled", "unavailable"):
        topics.append("refund")
    elif payments:
        topics.append("payments")
    if status == "delivered":
        topics.append("late_delivery")
    if draft.conflicts:
        topics.append("data_sources")
    topics = list(dict.fromkeys(topics))

    policy_ok = True
    for topic in topics:
        pol = await ctx.fetch("policy-agent", "get_policy", f"FETCH_POLICY_{topic.upper()}",
                              topic=topic)
        if not pol.ok:
            policy_ok = False
            break
        ctx.trace.emit(
            case_id=ctx.case_id, event_type="policy_decided", actor="policy-agent",
            decision_code=f"APPLY_{topic.upper()}_POLICY",
            evidence_refs=[pol.evidence["evidence_ref"]] if pol.evidence else None,
        )
    if not policy_ok:
        ctx.handoff("policy-agent", "GATEWAY_UNAVAILABLE")
        return _insufficient(ctx, draft, "POLICY_EVIDENCE_UNAVAILABLE")
    ctx.handoff("policy-agent", "POLICY_APPLIED")

    # --- coordinator: business rules on top of the evidence ------------------
    latest_refund = refunds[-1] if refunds else None

    if latest_refund is not None:
        amount = _round2(latest_refund.get("amount") or 0.0)
        if latest_refund.get("status") == "pending":
            draft.primary_issue = "refund_pending"
            draft.case_status = "action_required"
            draft.confidence = CONFIDENT_POLICY
            draft.cause_code = "REFUND_PENDING_WITHIN_SLA"
            draft.actions = ["INFORM_EXPECTED_REFUND_DATE"]
            draft.parties = [_party("payment_provider")]
            draft.claim_verdict = "supported"
            draft.claim_confidence = CONFIDENT_POLICY
        else:  # failed refund: the payment provider must re-issue it
            draft.primary_issue = "refund_failed"
            draft.case_status = "action_required"
            draft.confidence = CONFIDENT_POLICY
            draft.cause_code = "REFUND_GATEWAY_FAILURE"
            draft.refund = amount
            draft.refund_lines = [{
                "reason_code": "REISSUE_FAILED_REFUND",
                "amount_brl": amount,
                "entity_id": latest_refund.get("refund_id"),
            }]
            draft.actions = ["REISSUE_FAILED_REFUND"]
            draft.parties = [_party("payment_provider")]
            draft.claim_verdict = "supported"
            draft.claim_confidence = CONFIDENT_POLICY
    elif status == "canceled":
        if payments is None:
            return _insufficient(ctx, draft, "PAYMENT_EVIDENCE_UNAVAILABLE")
        if payments:
            draft.primary_issue = "canceled_order_paid"
            draft.case_status = "action_required"
            draft.confidence = CONFIDENT
            draft.cause_code = "ORDER_CANCELED_AFTER_CAPTURE"
            draft.refund = captured_total
            draft.refund_lines = [{
                "reason_code": "REFUND_FULL_CAPTURE",
                "amount_brl": captured_total,
                "entity_id": order["order_id"],
            }]
            draft.actions = ["REFUND_FULL_CAPTURE"]
            draft.parties = [_party("platform")]
            draft.claim_verdict = "supported"
            draft.claim_confidence = CONFIDENT
        else:
            draft.primary_issue = "unsupported_claim"
            draft.case_status = "no_action"
            draft.confidence = CONFIDENT
            draft.cause_code = "NO_CAPTURE_FOR_CANCELED_ORDER"
            draft.parties = [_party("customer")]
            draft.claim_verdict = "unsupported"
            draft.claim_confidence = CONFIDENT
    elif status == "unavailable":
        if payments is None:
            return _insufficient(ctx, draft, "PAYMENT_EVIDENCE_UNAVAILABLE")
        draft.primary_issue = "unavailable_order_paid"
        draft.case_status = "action_required"
        draft.confidence = CONFIDENT
        draft.cause_code = "ITEM_OUT_OF_STOCK_AFTER_CAPTURE"
        draft.refund = captured_total
        draft.refund_lines = [{
            "reason_code": "REFUND_FULL_CAPTURE",
            "amount_brl": captured_total,
            "entity_id": order["order_id"],
        }]
        draft.actions = ["REFUND_FULL_CAPTURE"]
        seller_id = draft.entities["seller_ids"][0] if draft.entities["seller_ids"] else None
        draft.parties = [_party("seller", seller_id)]
        draft.claim_verdict = "supported"
        draft.claim_confidence = CONFIDENT
    elif payments is None or items is None:
        return _insufficient(ctx, draft, "PAYMENT_EVIDENCE_UNAVAILABLE" if payments is None
                             else "ITEM_EVIDENCE_UNAVAILABLE")
    else:
        duplicate = _duplicate_capture(payments)
        if duplicate is not None:
            draft.primary_issue = "duplicate_charge"
            draft.case_status = "action_required"
            draft.confidence = CONFIDENT
            draft.cause_code = "DUPLICATE_CAPTURE_SAME_AUTHORIZATION"
            draft.refund = duplicate["payment_value"]
            draft.refund_lines = [{
                "reason_code": "REFUND_DUPLICATE_CAPTURE",
                "amount_brl": _round2(duplicate["payment_value"]),
                "entity_id": duplicate["payment_reference"],
            }]
            draft.actions = ["REFUND_DUPLICATE_CAPTURE"]
            draft.parties = [_party("payment_provider")]
            draft.claim_verdict = "supported"
            draft.claim_confidence = CONFIDENT
        elif captured_total - items_total > AMOUNT_TOLERANCE_BRL:
            difference = _round2(captured_total - items_total)
            draft.primary_issue = "payment_mismatch"
            draft.case_status = "action_required"
            draft.confidence = CONFIDENT
            draft.cause_code = "CAPTURED_TOTAL_EXCEEDS_ITEMS"
            draft.refund = difference
            draft.refund_lines = [{
                "reason_code": "REFUND_OVERCHARGE_DIFFERENCE",
                "amount_brl": difference,
                "entity_id": order["order_id"],
            }]
            draft.actions = ["REFUND_OVERCHARGE_DIFFERENCE"]
            draft.parties = [_party("platform")]
            draft.claim_verdict = "partially_supported"
            draft.claim_confidence = CONFIDENT
        elif status == "delivered" and delivery_ts is not None:
            estimated = _ts(order.get("order_estimated_delivery_date"))
            latest_limit = max(
                (_ts(i.get("shipping_limit_date")) for i in item_list if i.get("shipping_limit_date")),
                default=None,
            )
            handed = _ts(shipment.get("handed_to_carrier_at")) if shipment else None
            if estimated and delivery_ts.date() > estimated.date():
                from_seller = handed is not None and latest_limit is not None and handed > latest_limit
                draft.primary_issue = "late_delivery_seller" if from_seller else "late_delivery_logistics"
                draft.case_status = "action_required"
                draft.confidence = CONFIDENT
                if from_seller:
                    draft.cause_code = "LATE_HANDOVER_TO_CARRIER"
                    draft.parties = [_party("seller",
                                            draft.entities["seller_ids"][0]
                                            if draft.entities["seller_ids"] else None)]
                else:
                    draft.cause_code = "CARRIER_DELIVERY_DELAY"
                    draft.parties = [_party("logistics_provider",
                                            (shipment or {}).get("carrier_id"))]
                draft.refund = freight_total
                draft.refund_lines = [{
                    "reason_code": "REFUND_FREIGHT_LATE_DELIVERY",
                    "amount_brl": freight_total,
                    "entity_id": order["order_id"],
                }]
                draft.actions = ["REFUND_FREIGHT_LATE_DELIVERY"]
                draft.claim_verdict = "supported"
                draft.claim_confidence = CONFIDENT
            elif len(payments) > 1:
                draft.primary_issue = "valid_split_payment"
                draft.case_status = "no_action"
                draft.confidence = CONFIDENT
                draft.cause_code = "SPLIT_PAYMENT_TOTAL_MATCHES"
                draft.parties = []
                draft.claim_verdict = "unsupported"
                draft.claim_confidence = CONFIDENT
            else:
                draft.primary_issue = "unsupported_claim"
                draft.case_status = "no_action"
                draft.confidence = CONFIDENT
                draft.cause_code = "CLAIM_NOT_SUPPORTED_BY_EVIDENCE"
                draft.parties = [_party("customer")]
                draft.claim_verdict = "unsupported"
                draft.claim_confidence = CONFIDENT
        elif len(payments) > 1 and abs(captured_total - items_total) <= AMOUNT_TOLERANCE_BRL:
            draft.primary_issue = "valid_split_payment"
            draft.case_status = "no_action"
            draft.confidence = CONFIDENT
            draft.cause_code = "SPLIT_PAYMENT_TOTAL_MATCHES"
            draft.parties = []
            draft.claim_verdict = "unsupported"
            draft.claim_confidence = CONFIDENT
        else:
            draft.primary_issue = "unsupported_claim"
            draft.case_status = "no_action"
            draft.confidence = CONFIDENT
            draft.cause_code = "CLAIM_NOT_SUPPORTED_BY_EVIDENCE"
            draft.parties = [_party("customer")]
            draft.claim_verdict = "unsupported"
            draft.claim_confidence = CONFIDENT

    return _finalize(ctx, draft)


def _duplicate_capture(payments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Two captures with the same authorization_id and the same amount."""
    groups: dict[tuple[str, float], list[dict[str, Any]]] = {}
    for payment in payments:
        groups.setdefault((payment.get("authorization_id"), payment["payment_value"]), []).append(payment)
    for group in groups.values():
        if len(group) > 1:
            return group[-1]
    return None
