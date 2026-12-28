"""
auth.py

Phase 4 of the build route: real user accounts. Wraps Supabase's hosted
auth system (sign up, log in, log out) behind a small Streamlit login
screen. Nothing else in the app needs to know Supabase is the provider --
it just calls require_login() at the top and gets back whoever is signed
in, or never reaches the rest of the script at all.

Setup this file depends on (see README Part 4 for the full walkthrough):
  - A Supabase project, with Email sign-in enabled under
    Authentication -> Sign In / Providers.
  - Two values in .streamlit/secrets.toml (local) or the app's "Secrets"
    box on Streamlit Community Cloud (deployed):
        SUPABASE_URL = "https://<your-project-ref>.supabase.co"
        SUPABASE_KEY = "sb_publishable_...."   (the publishable/anon key)
"""

import streamlit as st
from supabase import create_client, Client


def get_supabase_client() -> Client:
    """One Supabase client per BROWSER SESSION, reused across reruns.

    This deliberately does NOT use @st.cache_resource. That decorator
    caches one shared object for the entire running app -- every visitor,
    forever -- which would mean every logged-in user's session (and the
    data queries that ride on it) share a single Supabase client. The
    moment two people are logged in at once, one user's authenticated
    session could leak into another user's requests. st.session_state is
    private per browser session, so storing the client there instead
    keeps each logged-in user's session fully separate from every other
    user's, which is exactly what the Row Level Security on the data
    tables is counting on."""
    if "_supabase_client" not in st.session_state:
        url = st.secrets["SUPABASE_URL"]
        key = st.secrets["SUPABASE_KEY"]
        st.session_state["_supabase_client"] = create_client(url, key)
    return st.session_state["_supabase_client"]


def get_current_user():
    """Returns {'id': ..., 'email': ...} for whoever is logged in this
    session, or None if nobody is."""
    return st.session_state.get("auth_user")


def _sign_up(email: str, password: str):
    """Returns None on success, or an error message string on failure."""
    supabase = get_supabase_client()
    try:
        supabase.auth.sign_up({"email": email, "password": password})
    except Exception as e:
        return str(e)
    return None


def _sign_in(email: str, password: str):
    """Returns None on success (and populates session state), or an
    error message string on failure."""
    supabase = get_supabase_client()
    try:
        result = supabase.auth.sign_in_with_password({"email": email, "password": password})
    except Exception as e:
        return str(e)
    st.session_state["auth_user"] = {"id": result.user.id, "email": result.user.email}
    st.session_state["auth_access_token"] = result.session.access_token
    # Belt-and-suspenders: explicitly attach this user's token to the data
    # API client too, so every table query this session makes afterwards
    # is authenticated as them (and therefore subject to their Row Level
    # Security policies), not an anonymous/public request.
    supabase.postgrest.auth(result.session.access_token)
    return None


def sign_out():
    supabase = get_supabase_client()
    try:
        supabase.auth.sign_out()
    except Exception:
        pass  # session is being cleared locally regardless
    st.session_state.pop("auth_user", None)
    st.session_state.pop("auth_access_token", None)
    # Throw away the client itself too, not just the login state on it --
    # the next person to use this browser session (or this same person
    # logging back in) starts from a completely clean slate.
    st.session_state.pop("_supabase_client", None)


def require_login():
    """Call this once, right after st.set_page_config(). If someone is
    already logged in this session, returns their user dict immediately.
    Otherwise it renders a login/sign-up screen and stops the script
    right there (st.stop()) -- nothing below this call runs until
    they've successfully logged in."""
    user = get_current_user()
    if user:
        return user

    st.title("Process Miner")
    st.caption("Sign in to access your process mining workspace.")

    tab_login, tab_signup = st.tabs(["Log in", "Sign up"])

    with tab_login:
        with st.form("login_form"):
            email = st.text_input("Email", key="login_email")
            password = st.text_input("Password", type="password", key="login_password")
            submitted = st.form_submit_button("Log in", type="primary")
        if submitted:
            if not email or not password:
                st.error("Enter both an email and a password.")
            else:
                error = _sign_in(email, password)
                if error:
                    st.error(f"Couldn't log in: {error}")
                else:
                    st.rerun()

    with tab_signup:
        with st.form("signup_form"):
            email = st.text_input("Email", key="signup_email")
            password = st.text_input("Password", type="password", key="signup_password")
            password2 = st.text_input("Confirm password", type="password", key="signup_password2")
            submitted = st.form_submit_button("Create account", type="primary")
        if submitted:
            if not email or not password:
                st.error("Enter both an email and a password.")
            elif password != password2:
                st.error("Passwords don't match.")
            elif len(password) < 6:
                st.error("Password must be at least 6 characters.")
            else:
                error = _sign_up(email, password)
                if error:
                    st.error(f"Couldn't sign up: {error}")
                else:
                    st.success("Account created. Switch to the 'Log in' tab to sign in.")

    st.stop()
