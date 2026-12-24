"""Only Open edX may use the quiz API. A new route is closed unless it is listed here."""
import hmac

from fastapi import Request
from fastapi.responses import JSONResponse

from app.config import BACKEND_SECRET

SECRET_HEADER = "X-Backend-Secret"

# The click tracker and its dashboard are a separate project and work without the secret.
TRACKER_API = "/api/analytics/"
PUBLIC_PAGES = {"/tracker.js", "/analytics.html", "/docs", "/openapi.json"}


async def guard(request: Request, call_next):
    """Runs before the body is read, so strangers cannot make the backend load large requests."""
    path = request.url.path
    if path not in PUBLIC_PAGES and not path.startswith(TRACKER_API):
        given = request.headers.get(SECRET_HEADER, "")
        if not hmac.compare_digest(given.encode("utf-8"), BACKEND_SECRET.encode("utf-8")):
            return JSONResponse(
                {"detail": "The quiz server does not accept this site. BACKEND_SECRET is missing or different."},
                status_code=401)
    return await call_next(request)
