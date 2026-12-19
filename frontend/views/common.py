"""Shared bits for the pages."""

import streamlit as st

from frontend.api_client import CareFlowClient


def get_client(role: str) -> CareFlowClient:
    """One client per browser session and role (tests put a fake in session_state)."""
    key = f"client:{role}"
    if key not in st.session_state:
        st.session_state[key] = CareFlowClient.for_role(role)
    return st.session_state[key]


def show_banner(banner: dict) -> None:
    if banner["level"] == "error":
        st.error(banner["text"], icon="🚨")
    else:
        st.warning(banner["text"], icon="⚠️")


def short_time(iso: str) -> str:
    return iso[:16].replace("T", " ") + " UTC"
