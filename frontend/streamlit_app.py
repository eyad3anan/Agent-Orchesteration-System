"""CareFlow UI. Run: uv run streamlit run frontend/streamlit_app.py

Talks only to the FastAPI service (never the DB or LLMs). Patient and clinician pages share one
app for the demo; a real deployment would serve them separately with per-user sign-in.
"""

import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)  # streamlit puts only frontend/ on the path

import streamlit as st  # noqa: E402

from frontend.views import clinician, history, patient  # noqa: E402

st.set_page_config(page_title="CareFlow", page_icon="🩺", layout="centered")
st.navigation(
    {
        "Patient": [st.Page(patient.render, title="Symptom check", icon="💬", default=True)],
        "Clinician": [
            st.Page(clinician.render, title="Approval queue", icon="✅", url_path="queue"),
            st.Page(history.render, title="Thread history", icon="🕘", url_path="history"),
        ],
    }
).run()
