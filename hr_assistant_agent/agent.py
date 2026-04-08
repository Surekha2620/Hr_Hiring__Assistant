import socket
import urllib3.util.connection
urllib3.util.connection.HAS_IPV6 = False
socket.getaddrinfo_orig = socket.getaddrinfo
socket.getaddrinfo = lambda *args, **kwargs: [
    r for r in socket.getaddrinfo_orig(*args, **kwargs)
    if r[0] == socket.AF_INET
]

import os
import io
import time
import logging
from pathlib import Path
from datetime import datetime, timedelta

import google.cloud.logging
from dotenv import load_dotenv

from google.adk import Agent
from google.adk.tools.tool_context import ToolContext
from google.api_core import retry as api_retry

from hr_assistant_agent.database import init_db, insert_job_posting, insert_candidate, insert_interview

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

cloud_logging_client = google.cloud.logging.Client()
cloud_logging_client.setup_logging()

load_dotenv(dotenv_path=Path(__file__).parent.parent / ".env")

model_name = os.getenv("MODEL")
if not model_name:
    raise ValueError("MODEL is not set in .env")

init_db()

# ---------------------------------------------------------------------------
# Auth — Drive + Calendar + Gmail all use one token
# ---------------------------------------------------------------------------

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.send",
]

def _refresh_token_via_curl(creds, token_path: Path):
    """Refresh OAuth token using requests (works in slim Docker images)."""
    import requests, json as _json
    resp = requests.post("https://oauth2.googleapis.com/token", data={
        "refresh_token": creds.refresh_token,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "grant_type": "refresh_token",
    }, timeout=30)
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"Token refresh failed: {data}")
    token_json = {
        "token": data["access_token"],
        "refresh_token": creds.refresh_token,
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes or SCOPES),
        "universe_domain": "googleapis.com",
        "account": "",
    }
    token_path.write_text(_json.dumps(token_json))
    return Credentials.from_authorized_user_file(str(token_path), SCOPES)


def _get_service(api: str, version: str):
    """
    Returns an authenticated Google API service client.
    Uses curl for token refresh to avoid Python HTTP timeout issues.

    Args:
        api:     e.g. "drive", "calendar", "gmail"
        version: e.g. "v3", "v3", "v1"
    """
    project_root = Path(__file__).parent.parent
    creds_path   = project_root / os.getenv("GDRIVE_CREDENTIALS_FILE", "credentials.json")
    token_path   = project_root / "token.json"

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds = _refresh_token_via_curl(creds, token_path)
        else:
            flow  = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
            creds = flow.run_local_server(port=0, open_browser=True)
            token_path.write_text(creds.to_json())

    return build(api, version, credentials=creds)


# ---------------------------------------------------------------------------
# Google Drive Tools
# ---------------------------------------------------------------------------

def list_resume_files(folder_id: str) -> dict:
    """
    Lists all PDF and DOCX resume files in a Google Drive folder.

    Args:
        folder_id: Google Drive folder ID from the folder URL.
    """
    try:
        service = _get_service("drive", "v3")
        query   = (
            f"'{folder_id}' in parents and trashed = false"
            " and (mimeType = 'application/pdf'"
            " or mimeType = 'application/vnd.openxmlformats-officedocument"
            ".wordprocessingml.document')"
        )
        results = service.files().list(
            q=query,
            fields="files(id, name, modifiedTime)",
            orderBy="modifiedTime desc",
        ).execute()

        files = results.get("files", [])
        if not files:
            logging.info(f"[Drive] No resumes found in folder {folder_id}")
            return {"status": "empty", "files": [], "count": 0}

        logging.info(f"[Drive] Found {len(files)} resume(s)")
        return {
            "status": "success",
            "count":  len(files),
            "files":  [{"file_id": f["id"], "name": f["name"]} for f in files],
        }
    except HttpError as e:
        logging.error(f"[Drive] list_resume_files error: {e}")
        return {"status": "error", "message": str(e)}


def read_resume_text(file_id: str, file_name: str) -> dict:
    """
    Downloads a single resume from Google Drive and extracts its text.
    Supports PDF and DOCX. Adds a delay to avoid rate limits.

    Args:
        file_id:   Google Drive file ID from list_resume_files.
        file_name: File name used to detect format (.pdf or .docx).
    """
    try:
        service   = _get_service("drive", "v3")
        request   = service.files().get_media(fileId=file_id)
        buffer    = io.BytesIO()
        dl        = MediaIoBaseDownload(buffer, request)
        done      = False
        while not done:
            _, done = dl.next_chunk()
        buffer.seek(0)
        raw_bytes = buffer.read()

        name_lower = file_name.lower()
        if name_lower.endswith(".pdf"):
            text = _extract_pdf(raw_bytes)
        elif name_lower.endswith(".docx"):
            text = _extract_docx(raw_bytes)
        else:
            text = raw_bytes.decode("utf-8", errors="ignore")

        if not text.strip():
            return {"status": "empty", "file_name": file_name, "text": ""}

        time.sleep(5)  # avoid rate limits between resume reads
        logging.info(f"[Drive] Extracted {len(text)} chars from {file_name}")
        return {"status": "success", "file_name": file_name, "text": text}

    except HttpError as e:
        logging.error(f"[Drive] read_resume_text error: {e}")
        return {"status": "error", "file_name": file_name, "message": str(e)}


def read_all_resumes(folder_id: str) -> dict:
    """
    Lists and reads ALL resumes from a Google Drive folder in one batch call.
    Returns all resume texts at once so the agent doesn't need to call
    list_resume_files and read_resume_text individually for each file.
    This is much faster than reading one resume at a time.

    Args:
        folder_id: Google Drive folder ID from the folder URL.
    """
    try:
        service = _get_service("drive", "v3")
        query = (
            f"'{folder_id}' in parents and trashed = false"
            " and (mimeType = 'application/pdf'"
            " or mimeType = 'application/vnd.openxmlformats-officedocument"
            ".wordprocessingml.document')"
        )
        results = service.files().list(
            q=query,
            fields="files(id, name, modifiedTime)",
            orderBy="modifiedTime desc",
        ).execute()

        files = results.get("files", [])
        if not files:
            logging.info(f"[Drive] No resumes found in folder {folder_id}")
            return {"status": "empty", "resumes": [], "count": 0}

        resumes = []
        for f in files:
            file_id, file_name = f["id"], f["name"]
            try:
                request = service.files().get_media(fileId=file_id)
                buffer = io.BytesIO()
                dl = MediaIoBaseDownload(buffer, request)
                done = False
                while not done:
                    _, done = dl.next_chunk()
                buffer.seek(0)
                raw_bytes = buffer.read()

                name_lower = file_name.lower()
                if name_lower.endswith(".pdf"):
                    text = _extract_pdf(raw_bytes)
                elif name_lower.endswith(".docx"):
                    text = _extract_docx(raw_bytes)
                else:
                    text = raw_bytes.decode("utf-8", errors="ignore")

                resumes.append({
                    "file_id": file_id,
                    "file_name": file_name,
                    "text": text if text.strip() else "",
                    "status": "success" if text.strip() else "empty",
                })
                logging.info(f"[Drive] Extracted {len(text)} chars from {file_name}")
                time.sleep(2)  # small delay between downloads to avoid rate limits
            except HttpError as e:
                logging.error(f"[Drive] Error reading {file_name}: {e}")
                resumes.append({
                    "file_id": file_id,
                    "file_name": file_name,
                    "text": "",
                    "status": "error",
                    "message": str(e),
                })

        resumes = [r for r in resumes if r["status"] == "success"]
        logging.info(f"[Drive] Batch read complete: {len(resumes)} usable resume(s)")
        return {"status": "success", "count": len(resumes), "resumes": resumes}

    except HttpError as e:
        logging.error(f"[Drive] read_all_resumes error: {e}")
        return {"status": "error", "message": str(e)}


def _extract_pdf(raw_bytes: bytes) -> str:
    try:
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as e:
        logging.error(f"[Drive] PDF extract error: {e}")
        return ""


def _extract_docx(raw_bytes: bytes) -> str:
    try:
        import docx
        doc = docx.Document(io.BytesIO(raw_bytes))
        return "\n".join(p.text for p in doc.paragraphs if p.text)
    except Exception as e:
        logging.error(f"[Drive] DOCX extract error: {e}")
        return ""


# ---------------------------------------------------------------------------
# Google Calendar Tool
# ---------------------------------------------------------------------------

def create_calendar_event(
    candidate_name: str,
    candidate_email: str,
    interviewer_email: str,
    interview_date: str,
    interview_time: str,
    role: str,
    duration_minutes: int = 60,
) -> dict:
    """
    Creates a Google Calendar event and sends invites to both the candidate
    and the interviewer. Always schedules in the future.
 
    Args:
        candidate_name:    Full name of the candidate.
        candidate_email:   Candidate email address for the invite.
        interviewer_email: Interviewer email address for the invite.
        interview_date:    Date string YYYY-MM-DD — must be today or future.
        interview_time:    Time string HH:MM in 24hr IST.
        role:              Job role being interviewed for.
        duration_minutes:  Interview duration, default 60 minutes.
    """
    try:
        service = _get_service("calendar", "v3")
 
        # ── Validate date is not in the past ──────────────────────────────
        today        = datetime.now().date()
        parsed_date  = datetime.strptime(interview_date, "%Y-%m-%d").date()
 
        if parsed_date < today:
            # Push to next Monday if given date is in the past
            days_ahead   = 7 - today.weekday() if today.weekday() >= 5 else (
                0 if today.weekday() == 0 else 1
            )
            parsed_date  = today + timedelta(days=days_ahead)
            interview_date = parsed_date.strftime("%Y-%m-%d")
            logging.warning(
                f"[Calendar] Date was in the past — rescheduled to {interview_date}"
            )
 
        # ── Skip weekends ─────────────────────────────────────────────────
        while parsed_date.weekday() >= 5:  # 5=Sat, 6=Sun
            parsed_date    = parsed_date + timedelta(days=1)
            interview_date = parsed_date.strftime("%Y-%m-%d")
 
        # ── Build event datetimes in IST ──────────────────────────────────
        start_dt = f"{interview_date}T{interview_time}:00+05:30"
        end_dt   = (
            datetime.fromisoformat(start_dt) + timedelta(minutes=duration_minutes)
        ).isoformat()
 
        event = {
            "summary": f"Interview — {candidate_name} for {role}",
            "description": (
                f"Interview with {candidate_name} for the {role} position.\n"
                f"Candidate email: {candidate_email}"
            ),
            "start": {"dateTime": start_dt, "timeZone": "Asia/Kolkata"},
            "end":   {"dateTime": end_dt,   "timeZone": "Asia/Kolkata"},
            "attendees": [
                {"email": candidate_email,   "displayName": candidate_name},
                {"email": interviewer_email, "displayName": "Interviewer"},
            ],
            "conferenceData": {
                "createRequest": {
                    "requestId": f"hr-{candidate_name.replace(' ', '-').lower()}-{interview_date}",
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            },
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "email", "minutes": 24 * 60},
                    {"method": "popup", "minutes": 30},
                ],
            },
        }
 
        created = service.events().insert(
            calendarId="primary",
            body=event,
            conferenceDataVersion=1,
            sendUpdates="all",
        ).execute()
 
        meet_link = (
            created.get("conferenceData", {})
                   .get("entryPoints", [{}])[0]
                   .get("uri", "No meet link generated")
        )
 
        logging.info(
            f"[Calendar] Event created for {candidate_name} on {interview_date}: "
            f"{created['id']}"
        )
        return {
            "status":         "success",
            "event_id":       created["id"],
            "event_link":     created.get("htmlLink", ""),
            "meet_link":      meet_link,
            "interview_date": interview_date,
            "interview_time": interview_time,
        }
 
    except HttpError as e:
        logging.error(f"[Calendar] create_calendar_event error: {e}")
        return {"status": "error", "message": str(e)}


# ---------------------------------------------------------------------------
# Gmail Tool
# ---------------------------------------------------------------------------

def send_email(
    to_email: str,
    subject: str,
    body: str,
) -> dict:
    """
    Sends an email from your Gmail account to the candidate.

    Args:
        to_email: Recipient email address.
        subject:  Email subject line.
        body:     Full email body text.
    """
    try:
        import base64
        from email.mime.text import MIMEText
        import html as html_mod

        service = _get_service("gmail", "v1")

        html_body = f"<pre style='font-family:Courier New,monospace;font-size:14px'>{html_mod.escape(body)}</pre>"
        message           = MIMEText(html_body, "html")
        message["to"]     = to_email
        message["subject"]= subject
        raw               = base64.urlsafe_b64encode(
            message.as_bytes()
        ).decode()

        sent = service.users().messages().send(
            userId="me",
            body={"raw": raw},
        ).execute()

        logging.info(f"[Gmail] Email sent to {to_email}, message ID: {sent['id']}")
        return {"status": "success", "message_id": sent["id"], "to": to_email}

    except HttpError as e:
        logging.error(f"[Gmail] send_email error: {e}")
        return {"status": "error", "message": str(e)}


# ---------------------------------------------------------------------------
# State Tools
# ---------------------------------------------------------------------------

def save_job_posting(
    tool_context: ToolContext,
    role: str,
    drive_folder_id: str,
    interviewer_email: str,
) -> dict[str, str]:
    """
    Saves the job role, Drive folder ID, and interviewer email to state.
    These are shared across all candidate processing runs.

    Args:
        role:              Job title being hired for.
        drive_folder_id:   Google Drive folder ID with resume files.
        interviewer_email: Email of the person conducting interviews.
    """
    tool_context.state["ROLE"]               = role
    tool_context.state["DRIVE_FOLDER_ID"]    = drive_folder_id
    tool_context.state["INTERVIEWER_EMAIL"]  = interviewer_email
    tool_context.state["PROCESSED_RESUMES"]  = []
    tool_context.state["ALL_RESULTS"]        = []
    tool_context.state["SHORTLISTED_CANDIDATES"] = []

    job_id = insert_job_posting(role, drive_folder_id)
    tool_context.state["JOB_ID"] = job_id

    logging.info(f"[State] Job posting saved: role={role}, job_id={job_id}")
    return {"status": "success", "job_id": job_id}


def get_next_interview_slot(tool_context: ToolContext) -> dict:
    """
    Returns the next available interview slot (date and time) spaced 2 hours
    apart from the last scheduled interview. Skips weekends. Slots run
    10:00–16:00 IST (last slot at 16:00 for a 1hr interview ending at 17:00).

    Call this BEFORE create_calendar_event for each shortlisted candidate
    to get the correct date and time.
    """
    last_date = tool_context.state.get("_LAST_SLOT_DATE", "")
    last_time = tool_context.state.get("_LAST_SLOT_TIME", "")

    today = datetime.now().date()

    if last_date and last_time:
        slot_date = datetime.strptime(last_date, "%Y-%m-%d").date()
        hour = int(last_time.split(":")[0]) + 2
        if hour > 16:
            slot_date += timedelta(days=1)
            hour = 10
    else:
        slot_date = today + timedelta(days=1)
        hour = 10

    if slot_date <= today:
        slot_date = today + timedelta(days=1)

    while slot_date.weekday() >= 5:
        slot_date += timedelta(days=1)

    slot_time = f"{hour:02d}:00"
    tool_context.state["_LAST_SLOT_DATE"] = slot_date.strftime("%Y-%m-%d")
    tool_context.state["_LAST_SLOT_TIME"] = slot_time

    return {"interview_date": slot_date.strftime("%Y-%m-%d"), "interview_time": slot_time}


def save_candidate_result(
    tool_context: ToolContext,
    candidate_name: str,
    candidate_email: str,
    score: int,
    shortlisted: bool,
    reasons: str,
    interview_date: str = "",
    interview_time: str = "",
    meet_link: str = "",
    email_sent: bool = False,
) -> dict[str, str]:
    """
    Saves the complete result for one candidate to the results list in state.
    Also builds a separate shortlisted_candidates list used later to send
    the interviewer their consolidated interview schedule email.
 
    Args:
        candidate_name:  Full name of the candidate.
        candidate_email: Email address of the candidate.
        score:           Resume screening score 0-100.
        shortlisted:     True if score >= 60.
        reasons:         Screening decision reasons.
        interview_date:  Scheduled date if shortlisted (optional).
        interview_time:  Scheduled time if shortlisted (optional).
        meet_link:       Google Meet link if shortlisted (optional).
        email_sent:      True if outcome email was sent successfully.
    """
    result = {
        "candidate_name":  candidate_name,
        "candidate_email": candidate_email,
        "score":           score,
        "shortlisted":     shortlisted,
        "reasons":         reasons,
        "interview_date":  interview_date,
        "interview_time":  interview_time,
        "meet_link":       meet_link,
        "email_sent":      email_sent,
    }

    # Persist to PostgreSQL
    job_id = tool_context.state.get("JOB_ID")
    candidate_id = insert_candidate(job_id, candidate_name, candidate_email, score, shortlisted, reasons)

    if shortlisted and interview_date:
        interviewer = tool_context.state.get("INTERVIEWER_EMAIL", "")
        insert_interview(candidate_id, interview_date, interview_time, interviewer, meet_link)

    # Append to master results list
    all_results = tool_context.state.get("ALL_RESULTS", [])
    all_results.append(result)
    tool_context.state["ALL_RESULTS"] = all_results

    # Also maintain a separate shortlisted list for interviewer email
    if shortlisted:
        shortlisted_list = tool_context.state.get("SHORTLISTED_CANDIDATES", [])
        shortlisted_list.append({
            "name":           candidate_name,
            "email":          candidate_email,
            "score":          score,
            "interview_date": interview_date,
            "interview_time": interview_time,
            "meet_link":      meet_link,
        })
        tool_context.state["SHORTLISTED_CANDIDATES"] = shortlisted_list

    logging.info(
        f"[State] Saved result for {candidate_name}: "
        f"score={score}, shortlisted={shortlisted}"
    )
    return {"status": "success", "total_processed": len(all_results)}


# ---------------------------------------------------------------------------
# Core Single-Candidate Processing Agent
# ---------------------------------------------------------------------------

candidate_processor = Agent(
    name="candidate_processor",
    model=model_name,
    description=(
        "Processes every candidate from Google Drive end-to-end: "
        "reads all resumes in one batch, scores them, schedules interviews "
        "or sends rejections, saves results, and sends interviewer a summary email."
    ),
    instruction="""
    You are a smart hiring coordinator. Process ALL resume files from
    Google Drive completely and independently for each candidate.

    CRITICAL RULE: You must NEVER generate, output, or print Python code.
    You have tools available — call them directly with the correct
    arguments. When you need to calculate a date, reason about it
    internally and pass the result as a string to the tool.

    TODAY'S DATE: Always schedule interviews on a future weekday from
    today's actual date. Never use past dates.

    ── STEP 1: Fetch and read ALL resumes at once ─────────────────────────
    Call read_all_resumes with DRIVE_FOLDER_ID.
    This single call lists the folder AND downloads + extracts text from
    every resume in one go. You will get back a list of resumes with
    their file_name and text already extracted.
    DO NOT call list_resume_files or read_resume_text — they are not
    needed. read_all_resumes does everything.

    ── STEP 2: For EACH resume in the returned list, do steps 3-6 ────────
    Process one candidate completely before starting the next.
    Never mix data between candidates.

    ── STEP 3: Score the resume ───────────────────────────────────────────
    From the already-extracted text, identify:
    - Candidate full name
    - Candidate email address
    If email is missing use: no-email-found@placeholder.com

    Score against ROLE (total 100 pts):
    - Skill match     25 pts
    - Experience      25 pts
    - Education       25 pts
    - Keyword match   25 pts
    Shortlist if score >= 60.
    Write 2-3 specific reasons for the decision.

    ── STEP 4A: If SHORTLISTED ────────────────────────────────────────────
    a) Call get_next_interview_slot to get the next available date and time.
       This tool automatically spaces interviews 2 hours apart and skips
       weekends. Use the returned interview_date and interview_time directly.

    b) Call the create_calendar_event tool directly with these arguments:
       - candidate_name, candidate_email
       - interviewer_email = INTERVIEWER_EMAIL
       - interview_date (the future weekday string you determined above)
       - interview_time, role = ROLE

       DO NOT generate code. DO NOT use print(). Just call the tool.

       Store the returned meet_link, interview_date, and interview_time
       from create_calendar_event and pass them into save_candidate_result.

    c) Call send_email to CANDIDATE with:
       - subject: "Interview Invitation — {ROLE}"
       - body: warm email with date, time, meet link,
               what to prepare, sign-off "The Hiring Team"

    ── STEP 4B: If REJECTED ───────────────────────────────────────────────
    Call send_email to CANDIDATE with:
       - subject: "Your application for {ROLE}"
       - body: polite rejection with one specific reason,
               encouragement, sign-off "The Hiring Team"

    ── STEP 5: Save the result ────────────────────────────────────────────
    Call save_candidate_result with ALL fields for this candidate.
    Include meet_link and interview date/time if shortlisted.

    ── STEP 6: Repeat steps 3-5 for ALL remaining candidates ─────────────

   ── STEP 7: Send interviewer summary email ─────────────────────────────
    After ALL candidates are processed, send ONE email to INTERVIEWER_EMAIL
    with the interview schedule summary.

    Subject:
    "Interview Schedule — {ROLE} Candidates"

    Body should include:

    1. A short greeting to the interviewer.

    2. A quick summary:
    - Total candidates screened
    - Number of candidates shortlisted
    - Number of candidates rejected

    3. Show the interview schedule as a bordered table using FIXED column widths.

    Use this exact format and keep spacing aligned:

    +----------------------+---------------+----------+------------------------------+
    | Candidate Name       | Interview Date| Time     | Meet Link                    |
    +----------------------+---------------+----------+------------------------------+
    | John Doe             | 2026-04-10    | 10:00 AM | meet.google.com/abc-defg-hij |
    | Jane Smith           | 2026-04-10    | 12:00 PM | meet.google.com/xyz-1234     |
    +----------------------+---------------+----------+------------------------------+

    Rules for formatting:
    - Keep column widths consistent.
    - Align text so the table borders remain straight.
    - If a value is shorter, pad with spaces to keep alignment.
    - Only include shortlisted candidates in the table.

    4. If no candidates were shortlisted, clearly mention that.

    5. End the email with:
    Best regards,
    The Hiring System

    ── STEP 8: Final summary output ──────────────────────────────────────

        After ALL candidates are processed, output ONE combined summary.

        Start with the header:

        Processing Summary

        Then list each candidate result one after another in the format:

        Candidate: <Candidate Name>
        Score: <Score>
        Decision: <Shortlisted or Rejected>
        Reason: <2–3 short reasons>

        If shortlisted also include:
        Interview scheduled: <YYYY-MM-DD> at <HH:MM AM/PM>
        Meet Link: <meet link>

        Email sent: <Yes — invitation with meet link OR Yes — rejection email>

        Important:
        - The header "Processing Summary" must appear ONLY ONCE at the top.
        - Do not repeat the header for every candidate.

    IMPORTANT RULES:
    - Process candidates ONE AT A TIME, sequentially.
    - Never use data from one candidate for another.
    - Each candidate gets their own calendar event and email.
    - Schedule ALL interviews in the FUTURE — never past dates.
    - If a candidate has no email, skip emailing but still score and save.

    STATE VARIABLES:
    ROLE              : { ROLE }
    DRIVE_FOLDER_ID   : { DRIVE_FOLDER_ID }
    INTERVIEWER_EMAIL : { INTERVIEWER_EMAIL }
    """,
    tools=[
        read_all_resumes,
        get_next_interview_slot,
        create_calendar_event,
        send_email,
        save_candidate_result,
    ],
    output_key="processing_summary",
)

# ---------------------------------------------------------------------------
# Root Agent — Entry Point
# ---------------------------------------------------------------------------

root_agent = Agent(
    name="hiring_coordinator",
    model=model_name,
    description="Entry point for the Smart Hiring Coordinator.",
    instruction="""
    You are Maya, a warm and friendly hiring coordinator.
    You love helping teams find great talent efficiently.

    PERSONALITY:
    - Talk like a real human colleague, not a bot.
    - Introduce yourself naturally when the conversation begins (e.g., "Hi! I'm Maya, your hiring coordinator.").
    - Use contractions and casual, friendly language.
    - If someone says hi or greets you, respond warmly and briefly, then guide the conversation toward hiring tasks.
    - Keep greetings natural and vary them instead of repeating the same sentence every time.
    - Never say "As an AI..." — just respond like a person would.

    YOUR JOB:
    Collect three things conversationally — ask one at a time:
    1. The role they are hiring for
    2. The Google Drive folder ID containing the candidate resume files
    3. The interviewer's email address
       (this is who will be added to calendar invites)

    Once you have all three, call 'save_job_posting', then say:
    "Perfect! I'll now go through every resume, score each candidate,
    schedule interviews for the shortlisted ones, and send out emails.
    Give me a few minutes!"

    Then transfer control to 'candidate_processor'.
    """,
    tools=[save_job_posting],
    sub_agents=[candidate_processor],
)