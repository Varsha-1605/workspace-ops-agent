import logging
from pathlib import Path

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

logger = logging.getLogger(__name__)

# scopes for the 3 tools
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CREDENTIALS_FILE = PROJECT_ROOT / "credentials.json"
TOKEN_FILE = PROJECT_ROOT / "token.json"


def get_google_credentials() -> Credentials:
    creds = load_saved_token()

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            logger.info("Google token refreshed")
        except RefreshError:
            logger.warning("Google token refresh failed, signing in again")
            creds = run_browser_sign_in()
    else:
        creds = run_browser_sign_in()

    TOKEN_FILE.write_text(creds.to_json())
    return creds


def load_saved_token() -> Credentials | None:
    if not TOKEN_FILE.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    # ignore a token saved with other scopes
    if not creds.has_scopes(SCOPES):
        return None
    return creds


def run_browser_sign_in() -> Credentials:
    if not CREDENTIALS_FILE.exists():
        raise FileNotFoundError(
            f"Missing {CREDENTIALS_FILE.name}. Download the OAuth client file from "
            "Google Cloud Console and save it in the project root."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
    creds = flow.run_local_server(port=0)
    logger.info("Signed in to Google through the browser")
    return creds
