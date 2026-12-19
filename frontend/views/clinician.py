"""Clinician approval queue: each card shows the proposal and its evidence, then a decision form."""

import streamlit as st

from frontend.api_client import ApiError
from frontend.render import esi_label, humanize, plain, priority_label
from frontend.views.common import get_client, short_time

ACTIONS = {
    "emergency_escalation": "Emergency escalation",
    "assign_esi": "Triage level (ESI)",
    "book_appointment": "Appointment booking",
    "send_message": "Message to patient",
}
PAGE = 50  # cards per "Show more"
MAX_CARDS = 500  # the API's cap
DECISIONS = {"approved": "Approve", "edited": "Edit and approve", "rejected": "Reject"}


def render() -> None:
    st.title("Approval queue")
    client = get_client("clinician")
    with st.sidebar:
        reviewer = st.text_input(
            "Your reviewer ID", value="clinician_demo", key="reviewer_id", max_chars=64
        )
    if flash := st.session_state.pop("flash", None):
        st.success(flash)

    left, right = st.columns([3, 1], vertical_alignment="bottom")
    action = left.selectbox(
        "Show",
        ["all", *ACTIONS],
        key="action_filter",
        format_func=lambda a: "All proposals" if a == "all" else ACTIONS[a],
    )
    right.button("Refresh", key="refresh", use_container_width=True)  # a click reruns the page
    try:
        limit = st.session_state.setdefault("queue_limit", PAGE)
        cards = client.pending(None if action == "all" else action, limit=limit)
    except ApiError as e:
        st.error(f"Couldn't load the queue: {e.message}")
        return
    if not cards:
        st.success(
            "No approvals waiting. New proposals appear here when a patient's intake is done."
        )
        return
    more = len(cards) == limit < MAX_CARDS
    shown = f"{len(cards)}+" if len(cards) == limit else str(len(cards))
    st.caption(f"{shown} waiting · most urgent first")
    for card in cards:
        _card(client, card, reviewer.strip())
    if more and st.button("Show more", key="more"):
        st.session_state["queue_limit"] = limit + PAGE
        st.rerun()


def _card(client, card: dict, reviewer: str) -> None:
    action, p, ctx = card["action"], card["proposal"], card.get("context") or {}
    with st.container(border=True):
        st.subheader(f"{priority_label(card['priority'])} · {ACTIONS.get(action, action)}")
        st.caption(
            f"Conversation ID: {card['thread_id']} · waiting since {short_time(card['created_at'])}"
        )
        try:
            VIEWS.get(action, _raw)(p, ctx)
            _decision_form(client, card, reviewer)
        except (KeyError, TypeError, ValueError):  # one malformed card must not hide the rest
            st.warning(
                "This proposal couldn't be displayed. Raw data below; open it in Thread history."
            )
            st.json(card, expanded=False)


def _esi(p: dict, ctx: dict) -> None:
    cols = st.columns(2)
    cols[0].metric("Proposed level", esi_label(p["esi_level"]))
    cols[1].metric("Model confidence", f"{p.get('confidence', 0):.0%}")
    st.markdown("**Rationale**  \n" + plain(p["rationale"]))
    if p.get("red_flags"):
        st.error("Red flags: " + ", ".join(humanize(f) for f in p["red_flags"]), icon="🚨")
    if ctx.get("reviewer_note"):
        st.info(f"Earlier reviewer note: {ctx['reviewer_note']}")
    with st.expander("Symptom record"):
        st.json(ctx.get("symptom_record") or {})
    _evidence(ctx.get("retrieved") or [], p.get("citations") or [])


def _evidence(retrieved: list[dict], citations: list[str]) -> None:
    with st.expander(
        f"Evidence ({len(retrieved)} guideline excerpts, cited: {', '.join(citations) or 'none'})"
    ):
        for r in retrieved:
            st.markdown(f"**{r['chunk_id']}** · {plain(r['source'])}")
            if r.get("snippet"):
                st.caption(plain(r["snippet"]))


def _slot(p: dict, ctx: dict) -> None:
    cols = st.columns(2)
    cols[0].metric("Proposed slot", short_time(p["start"]) if p.get("start") else p["slot_id"])
    cols[1].metric("Clinician", p.get("clinician") or "unknown")
    st.markdown("**Why this slot**  \n" + plain(p.get("reason") or ""))


def _message(p: dict, ctx: dict) -> None:
    if ctx.get("question"):
        st.markdown("**Patient asked**  \n" + plain(ctx["question"]))
    st.markdown("**Proposed reply**")
    with st.container(border=True):
        st.markdown(plain(p["rendered_text"]))
    _evidence(ctx.get("retrieved") or [], p.get("citations") or [])


def _emergency(p: dict, ctx: dict) -> None:
    flags = (
        ", ".join(humanize(f) for f in p.get("red_flags", []))
        or "none matched (escalated by the agents)"
    )
    st.error(f"Red flags: {flags}", icon="🚨")
    st.markdown("**Summary**\n" + "\n".join(f"- {plain(b)}" for b in p.get("summary_bullets", [])))
    st.caption("The patient was already told: " + plain(p.get("patient_message") or ""))


def _raw(p: dict, ctx: dict) -> None:
    st.json(p)


VIEWS = {
    "assign_esi": _esi,
    "book_appointment": _slot,
    "send_message": _message,
    "emergency_escalation": _emergency,
}


def _decision_form(client, card: dict, reviewer: str) -> None:
    key, p = card["approval_id"], card["proposal"]
    allowed, editable = card["allowed_decisions"], card["editable_fields"]
    acknowledge_only = allowed == ["approved"]
    with st.form(f"form_{key}"):
        decision = "approved"
        if not acknowledge_only:
            decision = st.radio(
                "Decision", allowed, format_func=DECISIONS.get, horizontal=True, key=f"d_{key}"
            )
        edits = {}
        if "esi_level" in editable:
            edits["esi_level"] = st.selectbox(
                "ESI level, if editing",
                [1, 2, 3, 4, 5],
                index=p["esi_level"] - 1,
                format_func=esi_label,
                key=f"esi_{key}",
            )
        if "rationale" in editable:
            edits["rationale"] = st.text_area(
                "Rationale, if editing", value=p["rationale"], key=f"why_{key}"
            )
        if "slot_id" in editable:
            slots = {s["slot_id"]: s for s in (card.get("context") or {}).get("available", [])} or {
                p["slot_id"]: p
            }
            edits["slot_id"] = st.selectbox(
                "Slot, if editing",
                list(slots),
                index=list(slots).index(p["slot_id"]) if p["slot_id"] in slots else 0,
                format_func=lambda s: (
                    f"{short_time(slots[s]['start'])} · {slots[s].get('clinician')}"
                    if slots[s].get("start")
                    else s
                ),
                key=f"slot_{key}",
            )
        if "rendered_text" in editable:
            edits["rendered_text"] = st.text_area(
                "Reply text, if editing", value=p["rendered_text"], key=f"text_{key}"
            )
        note = (
            st.text_area("Note (required to reject)", key=f"n_{key}", max_chars=2000)
            if "rejected" in allowed
            else ""
        )
        submitted = st.form_submit_button(
            "Acknowledge" if acknowledge_only else "Submit decision", type="primary"
        )
    if submitted:
        changed = {k: v for k, v in edits.items() if v != p.get(k)}
        _submit(client, card, reviewer, decision, changed, note.strip())


def _submit(client, card: dict, reviewer: str, decision: str, changed: dict, note: str) -> None:
    if not reviewer:
        st.error("Enter your reviewer ID in the sidebar first.")
        return
    if decision == "edited" and not changed:
        st.error("Change at least one field to edit, or choose Approve.")
        return
    if decision == "rejected" and not note:
        st.error("Add a note explaining why you're rejecting this proposal.")
        return
    try:
        client.approve(
            card["thread_id"],
            card["approval_id"],
            decision,
            reviewer,
            edited_payload=changed if decision == "edited" else None,
            note=note or None,
        )
    except ApiError as e:
        if e.code == "conflict":
            st.warning("This proposal was already decided by someone else. Refresh the queue.")
        else:
            st.error(f"Not recorded: {e.message}")
        return
    st.session_state["flash"] = (
        f"Recorded: {DECISIONS[decision].lower()} for {ACTIONS.get(card['action'], card['action'])}."
    )
    st.rerun()
