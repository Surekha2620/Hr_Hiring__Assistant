import os
import psycopg2
from datetime import datetime
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(dotenv_path=Path(__file__).parent.parent / ".env")


def _get_conn():
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT", "5432"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        dbname=os.getenv("DB_NAME", "hiring_data"),
    )


def init_db():
    conn = _get_conn()
    try:
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS job_postings (
                id SERIAL PRIMARY KEY,
                role TEXT,
                drive_folder_id TEXT,
                created_at TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS candidates (
                id SERIAL PRIMARY KEY,
                job_id INTEGER REFERENCES job_postings(id),
                name TEXT,
                email TEXT,
                score INTEGER,
                shortlisted BOOLEAN,
                reasons TEXT,
                created_at TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS interviews (
                id SERIAL PRIMARY KEY,
                candidate_id INTEGER REFERENCES candidates(id),
                date TEXT,
                time TEXT,
                interviewer TEXT,
                meeting_link TEXT,
                created_at TEXT
            )
        """)

        conn.commit()
        cursor.close()
    finally:
        conn.close()


def insert_job_posting(role, drive_folder_id):
    conn = _get_conn()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO job_postings (role, drive_folder_id, created_at) VALUES (%s, %s, %s) RETURNING id",
            (role, drive_folder_id, datetime.utcnow().isoformat()),
        )
        job_id = cursor.fetchone()[0]
        conn.commit()
        cursor.close()
        return job_id
    finally:
        conn.close()


def insert_candidate(job_id, name, email, score, shortlisted, reasons):
    conn = _get_conn()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO candidates (job_id, name, email, score, shortlisted, reasons, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (job_id, name, email, score, shortlisted, reasons, datetime.utcnow().isoformat()),
        )
        candidate_id = cursor.fetchone()[0]
        conn.commit()
        cursor.close()
        return candidate_id
    finally:
        conn.close()


def insert_interview(candidate_id, date, time, interviewer, link):
    conn = _get_conn()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO interviews (candidate_id, date, time, interviewer, meeting_link, created_at) VALUES (%s, %s, %s, %s, %s, %s)",
            (candidate_id, date, time, interviewer, link, datetime.utcnow().isoformat()),
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()


def get_all_candidates():
    conn = _get_conn()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT c.name, c.email, c.score, c.shortlisted, j.role
            FROM candidates c
            JOIN job_postings j ON c.job_id = j.id
        """)
        rows = cursor.fetchall()
        cursor.close()
        return rows
    finally:
        conn.close()
