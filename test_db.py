import sys
sys.path.insert(0, ".")

from hr_assistant_agent.database import (
    init_db, insert_job_posting, insert_candidate,
    insert_interview, get_all_candidates, _get_conn,
)

# 1. Create tables
init_db()
print("✅ Tables created")

# 2. Insert a job posting
job_id = insert_job_posting("Test Engineer", "fake_folder_id_123")
print(f"✅ Job inserted — job_id: {job_id}")

# 3. Insert a shortlisted candidate
cid1 = insert_candidate(job_id, "Alice Test", "alice@test.com", 75, True, "Strong skills")
print(f"✅ Candidate inserted — candidate_id: {cid1}")

# 4. Insert an interview for the shortlisted candidate
insert_interview(cid1, "2026-04-10", "10:00", "interviewer@test.com", "https://meet.google.com/test-link")
print("✅ Interview inserted")

# 5. Insert a rejected candidate (no interview)
cid2 = insert_candidate(job_id, "Bob Test", "bob@test.com", 40, False, "No experience")
print(f"✅ Rejected candidate inserted — candidate_id: {cid2}")

# 6. Query all candidates
rows = get_all_candidates()
print(f"\n📋 All candidates ({len(rows)} found):")
for r in rows:
    print(f"   {r}")

# 7. Verify interviews table
conn = _get_conn()
cur = conn.cursor()
cur.execute("SELECT * FROM interviews")
interviews = cur.fetchall()
print(f"\n📅 Interviews ({len(interviews)} found):")
for i in interviews:
    print(f"   {i}")
cur.close()
conn.close()

# 8. Cleanup test data
conn = _get_conn()
cur = conn.cursor()
cur.execute("DELETE FROM interviews WHERE meeting_link = 'https://meet.google.com/test-link'")
cur.execute("DELETE FROM candidates WHERE email IN ('alice@test.com', 'bob@test.com')")
cur.execute("DELETE FROM job_postings WHERE drive_folder_id = 'fake_folder_id_123'")
conn.commit()
cur.close()
conn.close()
print("\n🧹 Test data cleaned up")
