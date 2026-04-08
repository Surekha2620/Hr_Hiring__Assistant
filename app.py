import streamlit as st
import psycopg2
import os
import uuid
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(dotenv_path=Path(__file__).parent / ".env")

# ── Page config ──────────────────────────────────────────────────────────
st.set_page_config(page_title="Maya — Smart Hiring Coordinator", page_icon="👩‍💼", layout="wide")

# ── Custom CSS ───────────────────────────────────────────────────────────
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

html, body, [class*="css"] { font-family: 'Inter', sans-serif; }

.main-header {
    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
    padding: 2rem 2.5rem;
    border-radius: 16px;
    color: white;
    margin-bottom: 2rem;
}
.main-header h1 { margin: 0; font-size: 2rem; font-weight: 700; }
.main-header p  { margin: 0.3rem 0 0; opacity: 0.9; font-size: 1.05rem; }

.metric-card {
    background: white;
    border-radius: 14px;
    padding: 1.5rem;
    box-shadow: 0 2px 12px rgba(0,0,0,0.06);
    text-align: center;
    border-left: 5px solid;
}
.metric-card h2 { margin: 0; font-size: 2.2rem; font-weight: 700; }
.metric-card p  { margin: 0.2rem 0 0; color: #6b7280; font-size: 0.9rem; }

.candidate-card {
    background: white;
    border-radius: 14px;
    padding: 1.5rem;
    margin-bottom: 1rem;
    box-shadow: 0 2px 12px rgba(0,0,0,0.06);
    border-left: 5px solid;
}

.badge {
    display: inline-block;
    padding: 0.25rem 0.75rem;
    border-radius: 20px;
    font-size: 0.8rem;
    font-weight: 600;
}
.badge-green  { background: #d1fae5; color: #065f46; }
.badge-red    { background: #fee2e2; color: #991b1b; }

.score-bar-bg {
    background: #e5e7eb;
    border-radius: 10px;
    height: 10px;
    width: 100%;
    margin-top: 0.5rem;
}
.score-bar-fill {
    height: 10px;
    border-radius: 10px;
}

.interview-row {
    background: white;
    border-radius: 12px;
    padding: 1rem 1.5rem;
    margin-bottom: 0.75rem;
    box-shadow: 0 1px 8px rgba(0,0,0,0.05);
    display: flex;
    align-items: center;
    gap: 1rem;
}

.chat-msg-user {
    background: linear-gradient(135deg, #667eea, #764ba2);
    color: white; border-radius: 14px 14px 4px 14px;
    padding: 0.8rem 1.1rem; margin: 0.5rem 0; max-width: 75%;
    margin-left: auto; font-size: 0.95rem;
}
.chat-msg-bot {
    background: #f3f4f6; color: #1f2937;
    border-radius: 14px 14px 14px 4px;
    padding: 0.8rem 1.1rem; margin: 0.5rem 0; max-width: 75%;
    font-size: 0.95rem;
}
</style>
""", unsafe_allow_html=True)


# ── DB helpers ───────────────────────────────────────────────────────────
def get_conn():
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT", "5432"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        dbname=os.getenv("DB_NAME", "hiring_data"),
    )


@st.cache_data(ttl=30)
def load_jobs():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, role, drive_folder_id, created_at FROM job_postings ORDER BY id DESC")
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows


@st.cache_data(ttl=15)
def load_candidates(job_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, name, email, score, shortlisted, reasons, created_at "
        "FROM candidates WHERE job_id = %s ORDER BY score DESC",
        (job_id,),
    )
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows


@st.cache_data(ttl=15)
def load_interviews(job_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT c.name, c.email, i.date, i.time, i.interviewer, i.meeting_link "
        "FROM interviews i JOIN candidates c ON i.candidate_id = c.id "
        "WHERE c.job_id = %s ORDER BY i.date, i.time",
        (job_id,),
    )
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows


# ── Header ───────────────────────────────────────────────────────────────
st.markdown("""
<div class="main-header">
    <h1>👩‍💼 Maya — Smart Hiring Coordinator</h1>
    <p>AI-powered resume screening, interview scheduling &amp; candidate communication</p>
</div>
""", unsafe_allow_html=True)

# ── Sidebar: job selector ───────────────────────────────────────────────
jobs = load_jobs()

has_jobs = bool(jobs)
job_id = None
job_role = None

if has_jobs:
    job_options = {f"{j[1]}  (ID {j[0]})": j[0] for j in jobs}
    selected_label = st.sidebar.selectbox("📋 Select Job Posting", list(job_options.keys()))
    job_id = job_options[selected_label]
    job_role = next(j[1] for j in jobs if j[0] == job_id)
else:
    st.sidebar.info("No job postings yet. Use the Chat tab to get started!")

st.sidebar.markdown("---")
if st.sidebar.button("🔄 Refresh Data"):
    st.cache_data.clear()
    st.rerun()

# ── Load data ────────────────────────────────────────────────────────────
candidates = load_candidates(job_id) if job_id else []
interviews = load_interviews(job_id) if job_id else []

total       = len(candidates)
shortlisted = [c for c in candidates if c[4]]
rejected    = [c for c in candidates if not c[4]]
avg_score   = round(sum(c[3] for c in candidates) / total, 1) if total else 0

# ── Metrics row ──────────────────────────────────────────────────────────
c1, c2, c3, c4 = st.columns(4)

with c1:
    st.markdown(f"""
    <div class="metric-card" style="border-color:#667eea">
        <h2>{total}</h2><p>Total Candidates</p>
    </div>""", unsafe_allow_html=True)
with c2:
    st.markdown(f"""
    <div class="metric-card" style="border-color:#10b981">
        <h2>{len(shortlisted)}</h2><p>Shortlisted</p>
    </div>""", unsafe_allow_html=True)
with c3:
    st.markdown(f"""
    <div class="metric-card" style="border-color:#ef4444">
        <h2>{len(rejected)}</h2><p>Rejected</p>
    </div>""", unsafe_allow_html=True)
with c4:
    st.markdown(f"""
    <div class="metric-card" style="border-color:#f59e0b">
        <h2>{avg_score}</h2><p>Avg Score</p>
    </div>""", unsafe_allow_html=True)

st.markdown("<br>", unsafe_allow_html=True)

# ── Tabs ─────────────────────────────────────────────────────────────────
tab1, tab2, tab3, tab4 = st.tabs(["👥 Candidates", "📅 Interviews", "📊 Analytics", "💬 Chat with Maya"])

# ── Tab 1: Candidates ───────────────────────────────────────────────────
with tab1:
    if not candidates:
        st.info("No candidates yet. Use the Chat tab to talk to Maya and start processing resumes!")
    else:
        filter_choice = st.radio("Filter", ["All", "Shortlisted", "Rejected"], horizontal=True)
        if filter_choice == "Shortlisted":
            display = shortlisted
        elif filter_choice == "Rejected":
            display = rejected
        else:
            display = candidates

        for c in display:
            cid, name, email, score, is_short, reasons, created = c
            color = "#10b981" if is_short else "#ef4444"
            badge = '<span class="badge badge-green">✓ Shortlisted</span>' if is_short else '<span class="badge badge-red">✗ Rejected</span>'
            bar_color = "#10b981" if score >= 60 else "#f59e0b" if score >= 40 else "#ef4444"

            st.markdown(f"""
            <div class="candidate-card" style="border-color:{color}">
                <div style="display:flex; justify-content:space-between; align-items:center;">
                    <div>
                        <span style="font-size:1.15rem; font-weight:600;">{name}</span>
                        &nbsp;{badge}
                    </div>
                    <span style="font-size:1.5rem; font-weight:700; color:{color}">{score}</span>
                </div>
                <div style="color:#6b7280; font-size:0.85rem; margin-top:0.3rem;">📧 {email}</div>
                <div class="score-bar-bg">
                    <div class="score-bar-fill" style="width:{score}%; background:{bar_color};"></div>
                </div>
                <div style="margin-top:0.7rem; color:#374151; font-size:0.9rem;">{reasons}</div>
            </div>
            """, unsafe_allow_html=True)

# ── Tab 2: Interviews ───────────────────────────────────────────────────
with tab2:
    if not interviews:
        st.info("No interviews scheduled yet.")
    else:
        for iv in interviews:
            name, email, date, time_str, interviewer, meet = iv
            st.markdown(f"""
            <div class="interview-row">
                <div style="flex:1">
                    <div style="font-weight:600; font-size:1.05rem;">{name}</div>
                    <div style="color:#6b7280; font-size:0.85rem;">{email}</div>
                </div>
                <div style="text-align:center;">
                    <div style="font-weight:600;">📅 {date}</div>
                    <div style="color:#6b7280;">🕐 {time_str}</div>
                </div>
                <div style="text-align:right;">
                    <a href="{meet}" target="_blank" style="
                        background: linear-gradient(135deg, #667eea, #764ba2);
                        color: white; padding: 0.4rem 1rem; border-radius: 8px;
                        text-decoration: none; font-size: 0.85rem; font-weight: 500;
                    ">🔗 Join Meet</a>
                </div>
            </div>
            """, unsafe_allow_html=True)

# ── Tab 3: Analytics ─────────────────────────────────────────────────────
with tab3:
    if not candidates:
        st.info("No data to display yet. Use the Chat tab to talk to Maya and start processing resumes!")
    else:
        import plotly.graph_objects as go

        col1, col2 = st.columns(2)

        with col1:
            fig_pie = go.Figure(go.Pie(
                labels=["Shortlisted", "Rejected"],
                values=[len(shortlisted), len(rejected)],
                marker=dict(colors=["#10b981", "#ef4444"]),
                hole=0.5,
                textinfo="label+percent",
                textfont_size=14,
            ))
            fig_pie.update_layout(
                title="Selection Ratio",
                showlegend=False,
                margin=dict(t=50, b=20, l=20, r=20),
                height=350,
            )
            st.plotly_chart(fig_pie, use_container_width=True)

        with col2:
            sorted_c = sorted(candidates, key=lambda x: x[3], reverse=True)
            names  = [c[1] for c in sorted_c]
            scores = [c[3] for c in sorted_c]
            colors = ["#10b981" if c[4] else "#ef4444" for c in sorted_c]

            fig_bar = go.Figure(go.Bar(
                x=scores, y=names, orientation="h",
                marker_color=colors,
                text=scores, textposition="outside",
            ))
            fig_bar.update_layout(
                title="Candidate Scores",
                xaxis_title="Score",
                yaxis=dict(autorange="reversed"),
                margin=dict(t=50, b=20, l=20, r=20),
                height=max(300, len(names) * 50),
            )
            st.plotly_chart(fig_bar, use_container_width=True)

        # Score distribution
        fig_hist = go.Figure(go.Histogram(
            x=[c[3] for c in candidates],
            nbinsx=10,
            marker_color="#667eea",
        ))
        fig_hist.update_layout(
            title="Score Distribution",
            xaxis_title="Score", yaxis_title="Count",
            margin=dict(t=50, b=20, l=20, r=20),
            height=300,
        )
        st.plotly_chart(fig_hist, use_container_width=True)

# ── Tab 4: Chat with Maya (in-process ADK runner) ───────────────────────
import asyncio
from google.adk.runners import InMemoryRunner
from google.genai import types as genai_types
from hr_assistant_agent.agent import root_agent

@st.cache_resource
def get_runner():
    return InMemoryRunner(agent=root_agent, app_name="hr_assistant_agent")

def run_agent_turn(runner, user_id, session_id, message_text):
    """Run one conversational turn and return all agent text replies + tool events."""
    content = genai_types.Content(
        role="user", parts=[genai_types.Part(text=message_text)]
    )
    replies = []
    tool_events = []

    async def _run():
        # Ensure session exists before running
        existing = await runner.session_service.get_session(
            app_name="hr_assistant_agent", user_id=user_id, session_id=session_id
        )
        if not existing:
            await runner.session_service.create_session(
                app_name="hr_assistant_agent", user_id=user_id, session_id=session_id
            )
        async for event in runner.run_async(
            user_id=user_id, session_id=session_id, new_message=content
        ):
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if part.function_call:
                        tool_events.append({
                            "type": "call",
                            "name": part.function_call.name,
                            "args": dict(part.function_call.args) if part.function_call.args else {},
                        })
                    if part.function_response:
                        tool_events.append({
                            "type": "response",
                            "name": part.function_response.name,
                            "result": dict(part.function_response.response) if part.function_response.response else {},
                        })
                    if part.text and event.author != "user":
                        replies.append(part.text)

    loop = asyncio.new_event_loop()
    loop.run_until_complete(_run())
    loop.close()
    return replies, tool_events

with tab4:
    if "chat_user_id" not in st.session_state:
        st.session_state.chat_user_id = str(uuid.uuid4())
    if "chat_session_id" not in st.session_state:
        st.session_state.chat_session_id = str(uuid.uuid4())
    if "chat_messages" not in st.session_state:
        st.session_state.chat_messages = []

    st.markdown("#### 💬 Chat with Maya")
    st.caption("Talk to Maya — provide the role, Drive folder ID, and interviewer email. She'll process everything and show you the results right here.")

    # Render chat history
    for msg in st.session_state.chat_messages:
        if msg["role"] == "user":
            st.markdown(f'<div class="chat-msg-user">{msg["text"]}</div>', unsafe_allow_html=True)
        elif msg["role"] == "bot":
            st.markdown(f'<div class="chat-msg-bot">{msg["text"]}</div>', unsafe_allow_html=True)
        elif msg["role"] == "tools":
            with st.expander(f"🔧 Agent Activity — {msg['summary']}", expanded=False):
                for ev in msg["events"]:
                    if ev["type"] == "call":
                        args_str = ", ".join(f"{k}={v!r}" for k, v in ev["args"].items()) if ev["args"] else ""
                        st.code(f"→ {ev['name']}({args_str})", language="text")
                    else:
                        status = ev["result"].get("status", "")
                        st.code(f"← {ev['name']} → {status}", language="text")

    # Input
    user_input = st.chat_input("Type a message to Maya...")

    if user_input:
        st.session_state.chat_messages.append({"role": "user", "text": user_input})

        runner = get_runner()
        try:
            import time
            with st.spinner("Maya is working..."):
                last_err = None
                for _attempt in range(3):
                    try:
                        replies, tool_events = run_agent_turn(
                            runner,
                            st.session_state.chat_user_id,
                            st.session_state.chat_session_id,
                            user_input,
                        )
                        last_err = None
                        break
                    except Exception as e:
                        if "Session not found" in str(e):
                            st.session_state.chat_session_id = str(uuid.uuid4())
                            continue
                        elif "500 INTERNAL" in str(e) or "503 UNAVAILABLE" in str(e):
                            last_err = e
                            time.sleep(3 * (_attempt + 1))
                            continue
                        else:
                            raise
                if last_err:
                    raise last_err

            # Save tool activity if any
            if tool_events:
                call_names = [e["name"] for e in tool_events if e["type"] == "call"]
                summary = f"{len(call_names)} tool call(s): {', '.join(call_names[:5])}"
                if len(call_names) > 5:
                    summary += f" +{len(call_names)-5} more"
                st.session_state.chat_messages.append({
                    "role": "tools",
                    "summary": summary,
                    "events": tool_events,
                })

            # Save bot reply
            bot_text = "\n\n".join(replies) if replies else "⏳ Processing... send another message to check status."
            st.session_state.chat_messages.append({"role": "bot", "text": bot_text})

        except Exception as e:
            st.session_state.chat_messages.append({"role": "bot", "text": f"⚠️ Error: {e}"})

        # Clear cache so dashboard tabs pick up new data
        st.cache_data.clear()
        st.rerun()

    # Reset chat
    if st.session_state.chat_messages:
        if st.button("🗑️ Clear Chat"):
            st.session_state.chat_messages = []
            st.session_state.chat_session_id = str(uuid.uuid4())
            st.rerun() 