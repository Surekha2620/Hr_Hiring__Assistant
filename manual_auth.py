"""
Manual OAuth flow that uses curl for the token exchange
(bypasses Python's requests library which is timing out).
"""
import json
import subprocess
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.send",
]

# Read client secrets
with open("hr_assistant_agent/credentials.json") as f:
    secrets = json.load(f)["installed"]

CLIENT_ID = secrets["client_id"]
CLIENT_SECRET = secrets["client_secret"]
REDIRECT_URI = "http://localhost"

# Build auth URL (no PKCE so we can exchange manually)
auth_url = (
    f"https://accounts.google.com/o/oauth2/auth"
    f"?response_type=code"
    f"&client_id={CLIENT_ID}"
    f"&redirect_uri={REDIRECT_URI}"
    f"&scope={'%20'.join(s.replace('/', '%2F').replace(':', '%3A') for s in SCOPES)}"
    f"&access_type=offline"
    f"&prompt=consent"
)

print("\n1) Open this URL in your browser:\n")
print(auth_url)
print("\n2) Sign in and grant access.")
print("3) You'll be redirected to a page that won't load (that's OK).")
print("4) Copy the FULL URL from your browser's address bar and paste it here.\n")

redirect_response = input("Paste the redirect URL here: ").strip()

# Extract the code from the redirect URL
import urllib.parse
parsed = urllib.parse.urlparse(redirect_response)
code = urllib.parse.parse_qs(parsed.query).get("code", [None])[0]

if not code:
    print("ERROR: Could not find 'code' in the URL. Make sure you copied the full URL.")
    exit(1)

print(f"\nGot authorization code. Exchanging for token using curl...")

# Use curl to exchange code for token (since Python can't reach the endpoint)
result = subprocess.run([
    "curl", "-s", "-X", "POST", "https://oauth2.googleapis.com/token",
    "-d", f"code={code}",
    "-d", f"client_id={CLIENT_ID}",
    "-d", f"client_secret={CLIENT_SECRET}",
    "-d", f"redirect_uri={REDIRECT_URI}",
    "-d", "grant_type=authorization_code",
], capture_output=True, text=True)

token_data = json.loads(result.stdout)

if "error" in token_data:
    print(f"ERROR: {token_data}")
    exit(1)

# Build token.json in the format google-auth expects
token_json = {
    "token": token_data["access_token"],
    "refresh_token": token_data.get("refresh_token", ""),
    "token_uri": "https://oauth2.googleapis.com/token",
    "client_id": CLIENT_ID,
    "client_secret": CLIENT_SECRET,
    "scopes": SCOPES,
    "universe_domain": "googleapis.com",
    "account": "",
}

with open("token.json", "w") as f:
    json.dump(token_json, f, indent=2)

print("\ntoken.json saved successfully!")
print("You can now run your app normally.")
