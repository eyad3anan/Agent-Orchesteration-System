"""Patient symptom chat: send a message, follow the run, show the reply and any red-flag banner."""

import streamlit as st

from frontend.api_client import ApiError
from frontend.render import apply_event, new_chat, plain
from frontend.views.common import get_client, show_banner

BUSY = {"queued", "running", "awaiting_approval"}


def render() -> None:
    st.title("Symptom check")
    st.info(
        "**If you think this is an emergency, call your local emergency number now.**  \n"
        "This is a demo with made-up patients: don't enter real personal details.",
        icon="ℹ️",
    )
    chat = st.session_state.setdefault("chat", new_chat())
    client = get_client("patient")

    with st.sidebar:
        if st.button("Start a new conversation", key="new_chat"):
            st.session_state["chat"] = chat = new_chat()
        if chat["thread_id"]:
            st.caption(f"Conversation ID: {chat['thread_id']}")

    if chat["banner"]:
        show_banner(chat["banner"])
    if not chat["messages"]:
        st.markdown(
            "Describe your symptoms below: what is bothering you, when it started, and how bad it is from 0 to 10."
        )
    for m in chat["messages"]:
        with st.chat_message(m["role"]):
            st.markdown(plain(m["content"]))
    if chat["error"]:
        st.error(chat["error"])
    if chat["status"] == "awaiting_approval":
        st.info("A clinician is reviewing your case. This page updates by itself.", icon="🩺")
        _watch(client, chat)

    text = st.chat_input("Describe your symptoms", disabled=chat["status"] in BUSY, max_chars=4000)
    if text:
        _send(client, chat, text)


def _send(client, chat: dict, text: str) -> None:
    try:
        accepted = client.send_message(text, chat["thread_id"])
    except ApiError as e:
        if e.code == "conflict":
            st.warning("We're still working on your last message. Please wait a moment.")
        else:
            st.error(f"Your message was not sent. {e.message}")
        return
    chat["thread_id"], chat["status"] = accepted["thread_id"], "queued"
    chat["messages"].append({"role": "user", "content": text})
    _follow(client, chat)
    st.rerun()


def _follow(client, chat: dict) -> None:
    with st.status("Working on it…") as box:
        try:
            for e in client.events(chat["thread_id"], chat["last_seq"]):
                apply_event(chat, e)
                if chat["progress"]:
                    box.update(label=chat["progress"])
        except ApiError as e:
            chat["error"] = (
                f"Lost contact with the service: {e.message} Refresh the page to try again."
            )
            box.update(label="Connection problem", state="error")
            return
        box.update(label="Done", state="complete")


@st.fragment(run_every=5)
def _watch(client, chat: dict) -> None:
    """Poll while a clinician reviews; redraw the page when something new arrives."""
    before = chat["last_seq"]
    try:
        for e in client.events(chat["thread_id"], chat["last_seq"]):
            apply_event(chat, e)
    except ApiError:
        return  # try again on the next tick
    if chat["last_seq"] != before:
        st.rerun()
