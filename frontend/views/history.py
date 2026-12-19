"""Thread history: conversation plus the checkpoint timeline (clinician key)."""

import streamlit as st

from frontend.api_client import ApiError
from frontend.render import humanize, plain
from frontend.views.common import get_client, short_time


def render() -> None:
    st.title("Thread history")
    client = get_client("clinician")
    tid = st.text_input(
        "Conversation ID", key="history_thread", placeholder="Paste an ID from the approval queue"
    ).strip()
    if not tid:
        st.caption("Each card in the approval queue shows its conversation ID.")
        return
    try:
        task, steps = client.task(tid), client.history(tid)
    except ApiError as e:
        if e.status in (404, 422):
            st.info("No conversation with that ID.")
        else:
            st.error(f"Couldn't load the history: {e.message}")
        return

    cols = st.columns(2)
    cols[0].metric("Status", task["status"].replace("_", " "))
    cols[1].metric("Checkpoints", len(steps))
    st.caption(f"Last update: {short_time(task['updated_at'])}")
    flags = next(
        (s["state_diff"]["red_flags"] for s in reversed(steps) if s["state_diff"].get("red_flags")),
        [],
    )
    if flags:
        st.error("Red flags: " + ", ".join(humanize(f) for f in flags), icon="🚨")
    if task["pending_approval"]:
        st.warning(
            f"Waiting for a clinician decision: {task['pending_approval']['action'].replace('_', ' ')}"
        )

    st.subheader("Conversation")
    for m in task["messages"]:
        with st.chat_message(m["role"]):
            st.markdown(plain(m["content"]))

    st.subheader("Timeline")
    for s in steps:
        changed = ", ".join(s["state_diff"]) or "no changes"
        with st.expander(
            f"Step {s['step']} · next: {s['next_node'] or 'end'} · {short_time(s['ts'])}"
        ):
            st.caption(f"Changed: {changed}")
            st.json(s["state_diff"], expanded=False)
